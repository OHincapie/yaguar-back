"""Every number on the dashboard. All of it is computed by Postgres and grouped
into as few round trips as possible: the screen used to download every sale,
customer and stock level just to show five rows."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import DateTime, case, cast, literal
from sqlalchemy.dialects.postgresql import ARRAY
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.accounts.models import Company
from src.domains.agents.models import AgentAlert
from src.domains.customers.models import Customer
from src.domains.dashboard.periods import Bucket, Period
from src.domains.dashboard.schemas import (
    CashflowMonth,
    CriticalProduct,
    DashboardCharts,
    DashboardOverview,
    KpiPanel,
    OutflowSegment,
    PaymentMethodTotal,
    PeriodRead,
    PeriodTotals,
    RecentSale,
    SeriesPoint,
    Snapshot,
    TopCustomer,
    TopProduct,
)
from src.domains.expenses.models import ExpenseAccount
from src.domains.inventory.models import InventoryLevel
from src.domains.ledger.models import LedgerCategory, LedgerEntry, LedgerType
from src.domains.products.models import Product
from src.domains.purchases.models import Purchase, PurchaseStatus
from src.domains.sales.models import PaymentMethodConfig, Sale, SaleAbono, SaleLine, SalePayment, SaleStatus
from src.domains.suppliers.models import Supplier
from src.shared.margin import MarginBasis, normalize_basis
from src.shared.timezone import day_start, local_today
from src.shared.types import money

MONTH_LABELS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
OPEN_SALES = [SaleStatus.PENDIENTE, SaleStatus.VENCIDO]
OPEN_PURCHASES = [PurchaseStatus.BORRADOR, PurchaseStatus.EN_CAMINO, PurchaseStatus.ADUANA]
# Neutral slate for money that went out without an expense account (purchases).
NO_ACCOUNT_COLOR = "#64748B"

# Same rule as ledger.models.calendar_noon, in SQL: a manual expense stored at
# midnight UTC is a calendar date, not an instant.
_LEDGER_DATE = case(
    (
        LedgerEntry.account_id.is_not(None)  # type: ignore[union-attr]
        & (func.date_trunc("day", LedgerEntry.date, "UTC") == LedgerEntry.date),
        LedgerEntry.date + timedelta(hours=12),
    ),
    else_=LedgerEntry.date,
)

# What the products of a sale were sold for: before tax (it isn't the
# business's money) and after the discount.
_NET_SALE = Sale.subtotal - Sale.discount_amount

_SALE_ABONADO = (
    select(func.coalesce(func.sum(SaleAbono.amount), 0.0))
    .where(SaleAbono.sale_id == Sale.id)
    .correlate(Sale)
    .scalar_subquery()
)


def _bucket_index(moment, buckets: list[Bucket]):
    """1-based index of the bucket `moment` falls in. The boundaries are worked
    out here, not with date_trunc, so Postgres doesn't need to know the
    browser's timezone name and daylight saving changes come out right."""
    bounds = cast([b.start for b in buckets], ARRAY(DateTime(timezone=True)))
    return func.width_bucket(moment, bounds)


def _margin_pct(profit: float, revenue: float, cost: float, basis: MarginBasis) -> float | None:
    base = cost if basis == MarginBasis.COST else revenue
    return round(profit / base * 100, 1) if base > 0 else None


class DashboardService:
    def __init__(self, session: AsyncSession, company_id: str):
        self.session = session
        self.company_id = company_id

    async def _all(self, query) -> list:
        return list((await self.session.exec(query)).all())  # type: ignore

    def _sum_lines(self, value, sales_filter: tuple):
        """Sum of something over the lines of the selected sales."""
        return (
            select(func.coalesce(func.sum(value), 0.0))
            .select_from(SaleLine)
            .join(Sale, Sale.id == SaleLine.sale_id)  # type: ignore[arg-type]
            .where(*sales_filter)
        )

    async def _basis(self) -> MarginBasis:
        rows = await self._all(select(Company.margin_basis).where(Company.id == self.company_id))
        return normalize_basis(rows[0] if rows else None)

    def _sales_in(self, start: datetime, end: datetime):
        return (
            Sale.company_id == self.company_id,
            Sale.status != SaleStatus.CANCELADO,
            Sale.date >= start,
            Sale.date < end,
        )

    def _snapshot_columns(self, now: datetime) -> dict:
        """Figures that describe *right now* and don't depend on the period."""
        cid = self.company_id
        level_join = Product.id == InventoryLevel.product_id
        real_product = (
            InventoryLevel.company_id == cid,
            Product.is_bundle.is_(False),  # type: ignore[attr-defined]
            Product.is_archived.is_(False),  # type: ignore[attr-defined]
        )
        overdue = (
            Sale.company_id == cid,
            Sale.status.in_(OPEN_SALES),  # type: ignore[attr-defined]
            Sale.due_date.is_not(None),  # type: ignore[union-attr]
            Sale.due_date < now,  # type: ignore[operator]
        )
        open_orders = (Purchase.company_id == cid, Purchase.status.in_(OPEN_PURCHASES))  # type: ignore[attr-defined]
        return {
            "receivables": select(func.coalesce(func.sum(Customer.saldo), 0.0)).where(Customer.company_id == cid),
            "receivables_overdue": select(func.coalesce(func.sum(Sale.total - _SALE_ABONADO), 0.0)).where(*overdue),
            "overdue_count": select(func.count()).select_from(Sale).where(*overdue),
            "open_purchases_total": select(func.coalesce(func.sum(Purchase.total), 0.0)).where(*open_orders),
            "open_purchases_count": select(func.count()).select_from(Purchase).where(*open_orders),
            "critical_stock_count": select(func.count())
            .select_from(InventoryLevel)
            .join(Product, level_join)
            .where(*real_product, InventoryLevel.stock_qty <= InventoryLevel.min_stock),
            "inventory_value": select(func.coalesce(func.sum(InventoryLevel.stock_qty * Product.cost), 0.0))
            .select_from(InventoryLevel)
            .join(Product, level_join)
            .where(*real_product),
            "pending_alerts": select(func.count())
            .select_from(AgentAlert)
            .where(AgentAlert.company_id == cid, AgentAlert.status == "pending"),
        }

    async def _one_row(self, columns: dict) -> dict:
        """Several independent figures in a single round trip."""
        result = await self.session.exec(  # type: ignore
            select(*[q.scalar_subquery().label(name) for name, q in columns.items()])
        )
        return dict(result.one()._mapping)

    # --- Overview (the dashboard screen) --------------------------------

    async def overview(self, period: Period) -> DashboardOverview:
        now = datetime.now(timezone.utc)
        previous, sales_until = period.comparison(now)
        basis = await self._basis()
        snapshot = await self._one_row(self._snapshot_columns(now))

        return DashboardOverview(
            period=PeriodRead(
                first=period.first,
                last=period.last,
                previous_first=previous.first,
                previous_last=previous.last,
                previous_partial=sales_until < previous.end,
                granularity=period.granularity.value,
                timezone=period.tz.key,
            ),
            margin_basis=basis.value,
            totals=await self._totals(period, basis),
            previous=await self._totals(previous, basis, sales_until),
            series=await self._series(period),
            outflow_breakdown=await self._outflow_breakdown(period),
            payment_methods=await self._payment_methods(period),
            top_products=await self._top_products(period.start, period.end),
            top_customers=await self._top_customers(period),
            recent_sales=await self._recent_sales(period),
            critical_products=await self._critical_products(),
            snapshot=Snapshot(
                receivables=money(float(snapshot["receivables"])),
                receivables_overdue=money(float(snapshot["receivables_overdue"])),
                overdue_count=snapshot["overdue_count"],
                open_purchases_total=money(float(snapshot["open_purchases_total"])),
                open_purchases_count=snapshot["open_purchases_count"],
                critical_stock_count=snapshot["critical_stock_count"],
                inventory_value=money(float(snapshot["inventory_value"])),
                pending_alerts=snapshot["pending_alerts"],
            ),
        )

    async def _totals(self, period: Period, basis: MarginBasis, sales_until: datetime | None = None) -> PeriodTotals:
        in_period = self._sales_in(period.start, sales_until or period.end)
        # Expenses have a day but no time, so they always count by whole days.
        ledger = (LedgerEntry.company_id == self.company_id, _LEDGER_DATE >= period.start, _LEDGER_DATE < period.end)
        row = await self._one_row(
            {
                "sales_total": select(func.coalesce(func.sum(Sale.total), 0.0)).where(*in_period),
                "sales_count": select(func.count()).select_from(Sale).where(*in_period),
                "net": select(func.coalesce(func.sum(_NET_SALE), 0.0)).where(*in_period),
                "cost": self._sum_lines(SaleLine.qty * SaleLine.unit_cost, in_period),
                "units": self._sum_lines(SaleLine.qty, in_period),
                "outflow": select(func.coalesce(func.sum(LedgerEntry.debit), 0.0)).where(
                    *ledger, LedgerEntry.type == LedgerType.OUT
                ),
                "purchases": select(func.coalesce(func.sum(LedgerEntry.debit), 0.0)).where(
                    *ledger, LedgerEntry.type == LedgerType.OUT, LedgerEntry.category == LedgerCategory.COMPRAS
                ),
            }
        )
        net, cost = float(row["net"]), float(row["cost"])
        sales_total, count = float(row["sales_total"]), int(row["sales_count"])
        gross_profit = net - cost
        purchases = float(row["purchases"])
        expenses = float(row["outflow"]) - purchases
        return PeriodTotals(
            sales_total=money(sales_total),
            sales_count=count,
            avg_ticket=money(sales_total / count) if count else 0.0,
            units_sold=round(float(row["units"]), 2),
            cost_of_sales=money(cost),
            gross_profit=money(gross_profit),
            margin_pct=_margin_pct(gross_profit, net, cost, basis),
            expenses=money(expenses),
            purchases=money(purchases),
            # Purchases aren't subtracted: they turn into stock, and their cost
            # is already counted when each product is sold.
            net_profit=money(gross_profit - expenses),
        )

    async def _series(self, period: Period) -> list[SeriesPoint]:
        buckets = period.buckets()
        sale_bucket = _bucket_index(Sale.date, buckets).label("bucket")
        in_period = self._sales_in(period.start, period.end)
        sales = {
            index: (float(total), int(count), float(net))
            for index, total, count, net in await self._all(
                select(sale_bucket, func.sum(Sale.total), func.count(), func.sum(_NET_SALE))
                .where(*in_period)
                .group_by(sale_bucket)
            )
        }
        costs = {
            index: float(cost)
            for index, cost in await self._all(
                select(sale_bucket, func.sum(SaleLine.qty * SaleLine.unit_cost))
                .select_from(SaleLine)
                .join(Sale, Sale.id == SaleLine.sale_id)
                .where(*in_period)
                .group_by(sale_bucket)
            )
        }
        out_bucket = _bucket_index(_LEDGER_DATE, buckets).label("bucket")
        outflows = {
            index: float(amount)
            for index, amount in await self._all(
                select(out_bucket, func.sum(LedgerEntry.debit))
                .where(
                    LedgerEntry.company_id == self.company_id,
                    LedgerEntry.type == LedgerType.OUT,
                    _LEDGER_DATE >= period.start,
                    _LEDGER_DATE < period.end,
                )
                .group_by(out_bucket)
            )
        }
        points = []
        for index, bucket in enumerate(buckets, start=1):
            total, count, net = sales.get(index, (0.0, 0, 0.0))
            points.append(
                SeriesPoint(
                    start=bucket.key,
                    sales=money(total),
                    sales_count=count,
                    gross_profit=money(net - costs.get(index, 0.0)),
                    outflow=money(outflows.get(index, 0.0)),
                )
            )
        return points

    async def _outflow_breakdown(self, period: Period) -> list[OutflowSegment]:
        """Where the money went: one row per expense account, plus purchases."""
        rows = await self._all(
            select(
                ExpenseAccount.name,
                ExpenseAccount.color,
                LedgerEntry.category,
                func.sum(LedgerEntry.debit),
            )
            .select_from(LedgerEntry)
            .outerjoin(ExpenseAccount, ExpenseAccount.id == LedgerEntry.account_id)
            .where(
                LedgerEntry.company_id == self.company_id,
                LedgerEntry.type == LedgerType.OUT,
                _LEDGER_DATE >= period.start,
                _LEDGER_DATE < period.end,
            )
            .group_by(ExpenseAccount.id, ExpenseAccount.name, ExpenseAccount.color, LedgerEntry.category)
        )
        segments: dict[str, OutflowSegment] = {}
        for account, color, category, amount in rows:
            if not amount or amount <= 0:
                continue
            label = account or str(category)
            segment = segments.setdefault(label, OutflowSegment(label=label, color=color or NO_ACCOUNT_COLOR, amount=0.0))
            segment.amount = money(segment.amount + float(amount))
        return sorted(segments.values(), key=lambda s: s.amount, reverse=True)

    async def _payment_methods(self, period: Period) -> list[PaymentMethodTotal]:
        total = func.sum(SalePayment.amount)
        rows = await self._all(
            select(
                PaymentMethodConfig.name,
                PaymentMethodConfig.is_credit,
                total,
                func.count(func.distinct(SalePayment.sale_id)),
            )
            .select_from(SalePayment)
            .join(Sale, Sale.id == SalePayment.sale_id)
            .join(PaymentMethodConfig, PaymentMethodConfig.id == SalePayment.payment_method_id)
            .where(*self._sales_in(period.start, period.end))
            .group_by(PaymentMethodConfig.id, PaymentMethodConfig.name, PaymentMethodConfig.is_credit)
            .order_by(total.desc(), PaymentMethodConfig.name)
        )
        return [
            PaymentMethodTotal(name=name, is_credit=is_credit, amount=money(float(amount)), sales_count=count)
            for name, is_credit, amount, count in rows
        ]

    async def _top_products(self, start: datetime, end: datetime, limit: int = 5) -> list[TopProduct]:
        revenue = func.sum(SaleLine.qty * SaleLine.unit_price)
        rows = await self._all(
            select(
                Product.id,
                Product.sku,
                Product.name,
                Product.unit,
                func.sum(SaleLine.qty),
                revenue,
                func.sum((SaleLine.unit_price - SaleLine.unit_cost) * SaleLine.qty),
            )
            .select_from(SaleLine)
            .join(Sale, Sale.id == SaleLine.sale_id)
            .join(Product, Product.id == SaleLine.product_id)
            .where(*self._sales_in(start, end))
            .group_by(Product.id, Product.sku, Product.name, Product.unit)
            .order_by(revenue.desc(), Product.id)
            .limit(limit)
        )
        return [
            TopProduct(
                product_id=product_id,
                sku=sku,
                name=name,
                unit=unit,
                qty_sold=round(float(qty), 2),
                revenue=money(float(amount)),
                profit=money(float(profit)),
            )
            for product_id, sku, name, unit, qty, amount, profit in rows
        ]

    async def _top_customers(self, period: Period, limit: int = 5) -> list[TopCustomer]:
        total = func.sum(Sale.total)
        rows = await self._all(
            select(Customer.id, Customer.code, Customer.name, total, func.count(Sale.id))
            .select_from(Sale)
            .join(Customer, Customer.id == Sale.customer_id)
            .where(*self._sales_in(period.start, period.end))
            .group_by(Customer.id, Customer.code, Customer.name)
            .order_by(total.desc(), Customer.id)
            .limit(limit)
        )
        return [
            TopCustomer(customer_id=id, code=code, name=name, total=money(float(amount)), sales_count=count)
            for id, code, name, amount, count in rows
        ]

    async def _recent_sales(self, period: Period, limit: int = 6) -> list[RecentSale]:
        rows = await self._all(
            select(Sale, Customer.name)
            .outerjoin(Customer, Customer.id == Sale.customer_id)
            .where(*self._sales_in(period.start, period.end))
            .order_by(Sale.date.desc(), Sale.id)  # type: ignore[attr-defined]
            .limit(limit)
        )
        return [
            RecentSale(
                code=sale.code,
                customer_name=customer,
                date=sale.date,
                payment_method=sale.payment_method,
                status=sale.status,
                total=money(sale.total),
            )
            for sale, customer in rows
        ]

    async def _critical_products(self, limit: int = 5) -> list[CriticalProduct]:
        rows = await self._all(
            select(Product.sku, Product.name, Product.unit, InventoryLevel.stock_qty, InventoryLevel.min_stock)
            .select_from(InventoryLevel)
            .join(Product, Product.id == InventoryLevel.product_id)
            .where(
                InventoryLevel.company_id == self.company_id,
                Product.is_bundle.is_(False),
                Product.is_archived.is_(False),
                InventoryLevel.stock_qty <= InventoryLevel.min_stock,
            )
            # Furthest below its minimum first.
            .order_by(InventoryLevel.stock_qty - InventoryLevel.min_stock, Product.name)
            .limit(limit)
        )
        return [
            CriticalProduct(sku=sku, name=name, unit=unit, stock_qty=stock, min_stock=minimum)
            for sku, name, unit, stock, minimum in rows
        ]

    # --- Single figures (Ventas, the chat) ------------------------------

    async def kpis(self, tz: ZoneInfo) -> KpiPanel:
        now = datetime.now(timezone.utc)
        today = local_today(tz)
        basis = await self._basis()
        far_future = now + timedelta(days=36_500)

        def sales_since(start: datetime):
            return select(func.coalesce(func.sum(Sale.total), 0.0)).where(*self._sales_in(start, far_future))

        last_30 = self._sales_in(now - timedelta(days=30), far_future)
        denominator = Product.cost if basis == MarginBasis.COST else Product.price
        row = await self._one_row(
            {
                **self._snapshot_columns(now),
                "sales_today": sales_since(day_start(today, tz)),
                "sales_week": sales_since(day_start(today - timedelta(days=today.weekday()), tz)),
                "sales_month": sales_since(day_start(today.replace(day=1), tz)),
                "payables": select(func.coalesce(func.sum(Supplier.saldo), 0.0)).where(
                    Supplier.company_id == self.company_id
                ),
                "net_30d": select(func.coalesce(func.sum(_NET_SALE), 0.0)).where(*last_30),
                "cost_30d": self._sum_lines(SaleLine.qty * SaleLine.unit_cost, last_30),
                "avg_margin": select(func.coalesce(func.avg((Product.price - Product.cost) / denominator * 100), 0.0)).where(
                    Product.company_id == self.company_id,
                    Product.is_archived.is_(False),  # type: ignore[attr-defined]
                    denominator > literal(0),
                ),
            }
        )
        net, cost = float(row["net_30d"]), float(row["cost_30d"])
        return KpiPanel(
            sales_today=money(float(row["sales_today"])),
            sales_week=money(float(row["sales_week"])),
            sales_month=money(float(row["sales_month"])),
            receivables=money(float(row["receivables"])),
            receivables_overdue=money(float(row["receivables_overdue"])),
            payables=money(float(row["payables"])),
            open_purchases_total=money(float(row["open_purchases_total"])),
            critical_stock_count=row["critical_stock_count"],
            avg_margin_pct=round(float(row["avg_margin"]), 1),
            margin_30d_pct=_margin_pct(net - cost, net, cost, basis),
            margin_basis=basis.value,
        )

    # --- Kept for frontends published before the overview existed --------

    async def charts(self, tz: ZoneInfo) -> DashboardCharts:
        month = local_today(tz).replace(day=1)
        months: list[date] = []
        for _ in range(6):
            months.insert(0, month)
            month = (month - timedelta(days=1)).replace(day=1)

        cashflow = []
        for first in months:
            period = Period(first, (first + timedelta(days=32)).replace(day=1) - timedelta(days=1), tz)
            segments = await self._outflow_breakdown(period)
            inflow = await self._all(
                select(func.coalesce(func.sum(LedgerEntry.credit), 0.0)).where(
                    LedgerEntry.company_id == self.company_id,
                    LedgerEntry.type == LedgerType.IN,
                    _LEDGER_DATE >= period.start,
                    _LEDGER_DATE < period.end,
                )
            )
            cashflow.append(
                CashflowMonth(
                    month=first.strftime("%Y-%m"),
                    label=MONTH_LABELS[first.month - 1],
                    inflow=money(float(inflow[0])),
                    outflow=money(sum(s.amount for s in segments)),
                    outflow_breakdown=segments,
                )
            )
        now = datetime.now(timezone.utc)
        return DashboardCharts(
            cashflow=cashflow, top_products=await self._top_products(now - timedelta(days=30), now + timedelta(days=1))
        )
