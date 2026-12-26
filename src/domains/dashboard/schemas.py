from datetime import date, datetime

from pydantic import BaseModel


class KpiPanel(BaseModel):
    sales_today: float
    sales_week: float
    sales_month: float
    receivables: float
    # Portion of receivables past due (open credit sales with
    # due_date < now, abonos already subtracted).
    receivables_overdue: float
    # Kept for back-compat (sum of Supplier.saldo — dormant seed data);
    # the dashboard shows open_purchases_total instead.
    payables: float
    # Committed spend: purchase orders not yet received/cancelled.
    open_purchases_total: float
    critical_stock_count: int
    # Catalog-wide average margin (price vs cost of every product).
    avg_margin_pct: float
    # Realized margin over the last 30 days of actual sale lines —
    # None when there were no sales in the window (the UI falls back
    # to the catalog average).
    margin_30d_pct: float | None
    # Which basis the two margin numbers above are in ("price" | "cost"),
    # so the UI can label them and never shows a mismatched figure.
    margin_basis: str


class OutflowSegment(BaseModel):
    label: str
    color: str
    amount: float


class CashflowMonth(BaseModel):
    month: str  # "2026-02", for keys/sorting
    label: str  # "feb", for the axis
    inflow: float
    outflow: float
    # Breakdown of `outflow` by expense account (and "Compras" for
    # purchases), for stacked bars — segments sum to `outflow`.
    outflow_breakdown: list[OutflowSegment]


class TopProduct(BaseModel):
    product_id: str
    sku: str
    name: str
    unit: str
    qty_sold: float
    revenue: float
    profit: float


class DashboardCharts(BaseModel):
    """Everything the dashboard renders that isn't a single number:
    real monthly cashflow from the ledger (replaces the illustrative
    flowMonths mock the frontend shipped with) and the actually-sold
    top products (the old list was just the 5 most expensive ones)."""

    cashflow: list[CashflowMonth]  # 6 buckets, oldest first, zero-filled
    top_products: list[TopProduct]  # by revenue, last 30 days, max 5


class PeriodRead(BaseModel):
    first: date
    last: date
    # The period the totals are compared with.
    previous_first: date
    previous_last: date
    # True while the period is still running: `previous_last` is counted only
    # up to this same time of day.
    previous_partial: bool
    granularity: str  # "hour" | "day" | "week" | "month"
    timezone: str


class PeriodTotals(BaseModel):
    sales_total: float  # what customers were charged, tax included
    sales_count: int
    avg_ticket: float
    units_sold: float
    cost_of_sales: float
    gross_profit: float  # sales before tax and after discount, minus their cost
    margin_pct: float | None  # None when nothing was sold
    expenses: float
    purchases: float
    net_profit: float  # gross_profit - expenses


class SeriesPoint(BaseModel):
    start: str  # local "2026-03-01", or "2026-03-01T14:00" when hourly
    sales: float
    sales_count: int
    gross_profit: float
    outflow: float


class PaymentMethodTotal(BaseModel):
    name: str
    is_credit: bool
    amount: float
    sales_count: int


class TopCustomer(BaseModel):
    customer_id: str
    code: str
    name: str
    total: float
    sales_count: int


class RecentSale(BaseModel):
    code: str
    customer_name: str | None  # None = walk-in sale
    date: datetime
    payment_method: str
    status: str
    total: float


class CriticalProduct(BaseModel):
    sku: str
    name: str
    unit: str
    stock_qty: float
    min_stock: float


class Snapshot(BaseModel):
    """As of now, whatever the selected period."""

    receivables: float
    receivables_overdue: float
    overdue_count: int
    open_purchases_total: float
    open_purchases_count: int
    critical_stock_count: int
    inventory_value: float  # stock x cost
    pending_alerts: int


class DashboardOverview(BaseModel):
    period: PeriodRead
    margin_basis: str
    totals: PeriodTotals
    previous: PeriodTotals
    series: list[SeriesPoint]
    outflow_breakdown: list[OutflowSegment]
    payment_methods: list[PaymentMethodTotal]
    top_products: list[TopProduct]
    top_customers: list[TopCustomer]
    recent_sales: list[RecentSale]
    critical_products: list[CriticalProduct]
    snapshot: Snapshot
