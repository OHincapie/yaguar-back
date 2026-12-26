from datetime import datetime, timezone

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.accounts.models import Company
from src.domains.agents.models import AGENT_KEYS, AgentAlert, AgentConfig, PendingAgentTrigger
from src.shared.db import count_rows


class AgentRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_company_ids(self) -> list[str]:
        result = await self.session.exec(select(Company.id))  # type: ignore
        return result.all()

    # --- config -----------------------------------------------------

    async def get_configs(self, company_id: str) -> list[AgentConfig]:
        result = await self.session.exec(  # type: ignore
            select(AgentConfig).where(AgentConfig.company_id == company_id)
        )
        existing = {c.agent_key: c for c in result.all()}
        # Agents added after a company already existed won't have a config
        # row yet — default them to enabled/ask rather than 404ing.
        missing = [AgentConfig(company_id=company_id, agent_key=k) for k in AGENT_KEYS if k not in existing]
        return list(existing.values()) + missing

    async def get_config(self, company_id: str, agent_key: str) -> AgentConfig:
        result = await self.session.exec(  # type: ignore
            select(AgentConfig).where(AgentConfig.company_id == company_id, AgentConfig.agent_key == agent_key)
        )
        config = result.first()
        return config or AgentConfig(company_id=company_id, agent_key=agent_key)

    async def upsert_config(self, config: AgentConfig) -> AgentConfig:
        self.session.add(config)
        await self.session.commit()
        await self.session.refresh(config)
        return config

    # --- alerts -------------------------------------------------------

    async def create_alert(self, alert: AgentAlert) -> AgentAlert:
        self.session.add(alert)
        await self.session.commit()
        await self.session.refresh(alert)
        return alert

    async def get_alert(self, company_id: str, alert_id: str) -> AgentAlert | None:
        result = await self.session.exec(  # type: ignore
            select(AgentAlert).where(AgentAlert.company_id == company_id, AgentAlert.id == alert_id)
        )
        return result.first()

    async def list_alerts(self, company_id: str, status: str | None = None) -> list[AgentAlert]:
        query = select(AgentAlert).where(AgentAlert.company_id == company_id)
        if status:
            query = query.where(AgentAlert.status == status)
        result = await self.session.exec(query.order_by(AgentAlert.created_at.desc()))  # type: ignore
        return result.all()

    async def count_alerts(self, company_id: str, status: str) -> int:
        return await count_rows(
            self.session, select(AgentAlert.id).where(AgentAlert.company_id == company_id, AgentAlert.status == status)
        )

    async def update_alert(self, alert: AgentAlert) -> AgentAlert:
        self.session.add(alert)
        await self.session.commit()
        await self.session.refresh(alert)
        return alert

    # --- triggers -------------------------------------------------------

    async def create_trigger(self, trigger: PendingAgentTrigger, *, commit: bool = True) -> PendingAgentTrigger:
        self.session.add(trigger)
        if commit:
            await self.session.commit()
            await self.session.refresh(trigger)
        else:
            await self.session.flush()
        return trigger

    async def claim_triggers(self, company_id: str) -> list[PendingAgentTrigger]:
        """Takes every unprocessed breadcrumb of the company and marks it
        processed in the same transaction. Two tabs asking at once don't get
        the same ones (SKIP LOCKED), so nothing is proposed twice."""
        result = await self.session.exec(  # type: ignore
            select(PendingAgentTrigger)
            .where(
                PendingAgentTrigger.company_id == company_id,
                PendingAgentTrigger.processed_at.is_(None),  # type: ignore
            )
            .with_for_update(skip_locked=True)
        )
        triggers = list(result.all())
        now = datetime.now(timezone.utc)
        for trigger in triggers:
            trigger.processed_at = now
            self.session.add(trigger)
        await self.session.commit()
        return triggers
