"""The generic proposal graph shared by every agent: turn one detected
candidate into a human-readable proposal, persist it, pause for approval
(unless autonomy rules allow skipping that), then execute or discard it.

Adding a new agent (Yaco, Mara, Kuri) means adding a detector + a prompt
+ entries in build_proposal()/actions.py — not touching this file.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, TypedDict

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.agents.actions import execute_action
from src.domains.agents.llm import get_chat_model
from src.domains.agents.models import AgentAlert
from src.domains.agents.prompts import AGENT_SYSTEM_PROMPTS, AlertDraft
from src.domains.agents.repository import AgentRepository
from src.domains.ai_usage.models import AiUsageEvent
from src.domains.ai_usage.repository import AiUsageRepository
from src.shared.settings import settings
from src.shared.types import pesos


class AgentState(TypedDict):
    company_id: str
    agent_key: str
    thread_id: str
    candidate: dict[str, Any]
    proposal: dict[str, Any] | None
    alert_id: str | None
    can_auto: bool
    decision: str | None


def _checkpointer_conn_string() -> str:
    # AsyncPostgresSaver uses psycopg, not asyncpg — same Neon database,
    # different driver scheme than the rest of the app's SQLAlchemy URL.
    dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
    if not settings.database_ssl:
        return dsn
    return dsn if "sslmode=" in dsn else dsn + ("&" if "?" in dsn else "?") + "sslmode=require"


@asynccontextmanager
async def get_checkpointer():
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(_checkpointer_conn_string()) as checkpointer:
        yield checkpointer


def build_proposal(candidate: dict[str, Any], draft: AlertDraft) -> dict[str, Any]:
    if candidate["type"] == "quiebre":
        action = {
            "name": "create_purchase",
            "args": {
                "supplier_id": candidate["supplier_id"],
                "product_id": candidate["product_id"],
                "qty": candidate["suggested_qty"],
                "unit_cost": candidate["unit_cost"],
                "notes": "Generada automáticamente por Inti (agente de inventario)",
            },
        }
        auto_amount = candidate["total_cost"]
        context = [
            {"k": "Stock actual", "v": f"{candidate['stock_qty']:g} und"},
            {"k": "Punto mínimo", "v": f"{candidate['min_stock']:g} und"},
            {"k": "Sugerido", "v": f"{candidate['suggested_qty']:g} und"},
            {"k": "Costo OC", "v": f"{pesos(candidate['total_cost'])}"},
        ]
    elif candidate["type"] == "reorden_predictivo":
        action = {
            "name": "create_purchase",
            # product_id for sweep de-dup (keys on args.product_id); Yaco and
            # Inti have distinct agent_keys so a product could in theory get
            # one from each, but the detector's "above minimum" guard keeps
            # their candidate sets disjoint.
            "args": {
                "supplier_id": candidate["supplier_id"],
                "product_id": candidate["product_id"],
                "qty": candidate["suggested_qty"],
                "unit_cost": candidate["unit_cost"],
                "notes": "Generada automáticamente por Yaco (agente de compras)",
            },
        }
        auto_amount = candidate["total_cost"]
        context = [
            {"k": "Venta diaria", "v": f"{candidate['daily_rate']:g} und"},
            {"k": "Cobertura", "v": f"{candidate['days_of_cover']:g} días"},
            {"k": "Sugerido", "v": f"{candidate['suggested_qty']:g} und"},
            {"k": "Costo OC", "v": f"{pesos(candidate['total_cost'])}"},
        ]
    elif candidate["type"] == "baja_rotacion":
        action = {
            "name": "update_product_price",
            # product_id included for sweep_company's de-dup (which keys on
            # args.product_id || args.sku, while candidates carry the UUID).
            # Without it the sku-only args never matched the candidate's
            # product_id and every daily sweep re-proposed the same product
            # — found with 105 duplicate pending alerts when the Inicio
            # alert rail was connected to real data. The margen branch
            # below already had this fix; this branch never got it.
            "args": {"sku": candidate["sku"], "product_id": candidate["product_id"], "new_price": candidate["suggested_price"]},
        }
        # A price change is never auto-applied regardless of the autonomy
        # config — "auto_limit" is defined as a $ ceiling on purchase
        # orders for this agent, it has no meaning for pricing.
        auto_amount = None
        days = candidate["days_since_last_sale"]
        context = [
            {"k": "Sin venta", "v": f"{days} días" if days is not None else "nunca"},
            {"k": "Capital", "v": f"{pesos(candidate['stock_value'])}"},
            {"k": "Precio actual", "v": f"{pesos(candidate['current_price'])}"},
            {"k": "Precio sugerido", "v": f"{pesos(candidate['suggested_price'])}"},
        ]
    elif candidate["type"] in ("margen_negativo", "margen_bajo"):
        action = {
            "name": "update_product_price",
            # product_id is included so sweep_company's de-dup logic
            # (which keys on args.product_id || args.sku) can suppress a
            # duplicate proposal while a previous one is still pending.
            "args": {"sku": candidate["sku"], "product_id": candidate["product_id"], "new_price": candidate["suggested_price"]},
        }
        # Price changes are never auto-applied — a human should always
        # decide to move the price, even if autonomy is set to "auto".
        auto_amount = None
        context = [
            {"k": "Margen actual", "v": f"{candidate['margin_pct']}%"},
            {"k": "Costo", "v": f"{pesos(candidate['cost'])}"},
            {"k": "Precio actual", "v": f"{pesos(candidate['current_price'])}"},
            {"k": "Precio sugerido", "v": f"{pesos(candidate['suggested_price'])}"},
            {"k": "Margen sugerido", "v": f"{candidate['suggested_margin_pct']}%"},
        ]
    elif candidate["type"] == "cobro_vencido":
        action = {
            "name": "mark_sale_overdue",
            # dedup_key (the sale id) so sweep_company suppresses a duplicate
            # while a proposal for this sale is still pending.
            "args": {"sale_code": candidate["sale_code"], "dedup_key": candidate["dedup_key"]},
        }
        # Never auto-applied — chasing a payment is a human decision.
        auto_amount = None
        context = [
            {"k": "Cliente", "v": candidate["customer_name"]},
            {"k": "Vencido hace", "v": f"{candidate['days_overdue']} días"},
            {"k": "Saldo", "v": f"{pesos(candidate['saldo'])}"},
            {"k": "Total", "v": f"{pesos(candidate['total'])}"},
        ]
    elif candidate["type"] == "categoria_incorrecta":
        action = {
            "name": "update_product_category",
            # product_id rides along for sweep_company's de-dup (keys on
            # args.product_id || args.sku), same as the price branches.
            "args": {
                "sku": candidate["sku"],
                "product_id": candidate["product_id"],
                "new_category_id": candidate["new_category_id"],
            },
        }
        # Data-structure changes are never auto-applied — a human confirms
        # every recategorization, even with autonomy set to "auto".
        auto_amount = None
        context = [
            {"k": "Categoría actual", "v": candidate["current_category"]},
            {"k": "Sugerida", "v": candidate["suggested_category"]},
            {"k": "Confianza", "v": f"{candidate['confidence']}%"},
            {"k": "Motivo", "v": candidate["reason"]},
        ]
    else:
        raise ValueError(f"Unknown candidate type: {candidate['type']!r}")

    return {"title": draft.title, "body": draft.body, "context": context, "action": action, "auto_amount": auto_amount}


def _build_graph(session: AsyncSession, checkpointer):
    repo = AgentRepository(session)
    usage_repo = AiUsageRepository(session)

    async def compose(state: AgentState) -> dict[str, Any]:
        candidate = state["candidate"]
        model = get_chat_model().with_structured_output(AlertDraft)
        system = AGENT_SYSTEM_PROMPTS[state["agent_key"]]
        # with_structured_output() returns only the parsed AlertDraft, not
        # the underlying AIMessage — a callback is the least invasive way
        # to get token usage out without restructuring this call (the
        # alternative, include_raw=True, changes the return shape to
        # {"raw", "parsed", "parsing_error"} and would ripple through every
        # line below that assumes `draft` is already an AlertDraft).
        usage_callback = UsageMetadataCallbackHandler()
        draft: AlertDraft = await model.ainvoke(
            [
                ("system", system),
                ("human", f"Datos de la situación detectada (ya calculados, no los inventes): {candidate}"),
            ],
            config={"callbacks": [usage_callback]},
        )
        # Not inside persist()/gate()'s interrupt-safety split — compose()
        # itself never calls interrupt(), so (per the gotcha documented on
        # persist() below) it only ever runs once per graph invocation, no
        # risk of a duplicate usage row on resume.
        for model_name, usage in usage_callback.usage_metadata.items():
            await usage_repo.create(
                AiUsageEvent(
                    company_id=state["company_id"],
                    source=f"agent:{state['agent_key']}",
                    model=model_name,
                    input_tokens=usage.get("input_tokens"),
                    output_tokens=usage.get("output_tokens"),
                    cached_input_tokens=(usage.get("input_token_details") or {}).get("cache_read"),
                )
            )
        return {"proposal": build_proposal(candidate, draft)}

    async def persist(state: AgentState) -> dict[str, Any]:
        # A separate node from gate() on purpose: LangGraph re-runs a node
        # from the top when it's resumed past an interrupt() inside it, so
        # any DB write placed before that interrupt() call in the *same*
        # node would happen twice (a duplicate AgentAlert, in this case).
        # Splitting the write into its own node means it's already
        # checkpointed as done before gate() ever pauses — resuming only
        # re-runs gate(), whose sole job is the interrupt() call itself.
        proposal = state["proposal"]
        assert proposal is not None

        config = await repo.get_config(state["company_id"], state["agent_key"])
        auto_amount = proposal["auto_amount"]
        can_auto = config.enabled and config.autonomy == "auto" and auto_amount is not None and auto_amount <= (config.auto_limit or 0)

        alert = AgentAlert(
            company_id=state["company_id"],
            agent_key=state["agent_key"],
            title=proposal["title"],
            body=proposal["body"],
            context=proposal["context"],
            proposed_action=proposal["action"],
            status="auto_applied" if can_auto else "pending",
            thread_id=state["thread_id"],
        )
        alert = await repo.create_alert(alert)
        return {"alert_id": alert.id, "can_auto": can_auto}

    async def gate(state: AgentState) -> dict[str, Any]:
        if state["can_auto"]:
            return {"decision": "approve"}
        decision = interrupt({"alert_id": state["alert_id"]})
        return {"decision": decision}

    async def execute(state: AgentState) -> dict[str, Any]:
        alert = await repo.get_alert(state["company_id"], state["alert_id"])  # type: ignore[arg-type]
        assert alert is not None
        now = datetime.now(timezone.utc)

        if state["decision"] != "approve":
            alert.status = "rejected"
            alert.resolved_at = now
            await repo.update_alert(alert)
            return {}

        try:
            result = await execute_action(state["company_id"], alert.proposed_action, session)
            alert.status = "auto_applied" if alert.status == "auto_applied" else "approved"
            alert.result = result
        except Exception as exc:  # noqa: BLE001 — surfaced to the user via the alert, not raised
            # The action may have staged part of its writes before failing;
            # without the rollback, saving the alert would commit them too.
            await session.rollback()
            alert = await repo.get_alert(state["company_id"], state["alert_id"])  # type: ignore[arg-type]
            assert alert is not None
            alert.status = "failed"
            alert.result = {"error": str(exc)}
        alert.resolved_at = now
        await repo.update_alert(alert)
        return {}

    graph = StateGraph(AgentState)
    graph.add_node("compose", compose)
    graph.add_node("persist", persist)
    graph.add_node("gate", gate)
    graph.add_node("execute", execute)
    graph.add_edge(START, "compose")
    graph.add_edge("compose", "persist")
    graph.add_edge("persist", "gate")
    graph.add_edge("gate", "execute")
    graph.add_edge("execute", END)
    return graph.compile(checkpointer=checkpointer)


async def run_proposal(company_id: str, agent_key: str, candidate: dict[str, Any], session: AsyncSession) -> None:
    """Kick off a new proposal for one detected candidate. Runs to
    completion if autonomy allows auto-apply, otherwise pauses at gate()
    with the AgentAlert already persisted as 'pending'."""
    import uuid

    thread_id = str(uuid.uuid4())
    async with get_checkpointer() as checkpointer:
        graph = _build_graph(session, checkpointer)
        await graph.ainvoke(
            {
                "company_id": company_id,
                "agent_key": agent_key,
                "thread_id": thread_id,
                "candidate": candidate,
                "proposal": None,
                "alert_id": None,
                "can_auto": False,
                "decision": None,
            },
            config={"configurable": {"thread_id": thread_id}},
        )


async def resume_proposal(alert: AgentAlert, decision: str, session: AsyncSession) -> None:
    async with get_checkpointer() as checkpointer:
        graph = _build_graph(session, checkpointer)
        await graph.ainvoke(Command(resume=decision), config={"configurable": {"thread_id": alert.thread_id}})
