"""Indexes for the queries every screen runs.

Postgres doesn't index foreign keys by itself, so opening a sale read the whole
sale_lines table, and the lists sorted by date read every row of the company.
Only adds indexes: no row and no column is touched, it can run while the app is
in use, and running it twice does nothing.

The app works without them (just slower), so the order between this and the
deploy doesn't matter. To apply by hand on Neon, run the statements in INDEXES
as "CREATE INDEX IF NOT EXISTS <name> ON <table> (<columns>)" and then
UPDATE alembic_version SET version_num = '0015_indexes'.

Revision ID: 0015_indexes
Revises: 0014_product_archive
Create Date: 2026-12-26
"""

from alembic import op

revision = "0015_indexes"
down_revision = "0014_product_archive"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_sales_company_date", "sales", "company_id, date DESC"),
    ("ix_sale_lines_sale_id", "sale_lines", "sale_id"),
    ("ix_sale_lines_product_id", "sale_lines", "product_id"),
    ("ix_sale_payments_sale_id", "sale_payments", "sale_id"),
    ("ix_purchases_company_date", "purchases", "company_id, date DESC"),
    ("ix_purchase_lines_purchase_id", "purchase_lines", "purchase_id"),
    ("ix_purchase_lines_product_id", "purchase_lines", "product_id"),
    ("ix_ledger_entries_company_date", "ledger_entries", "company_id, date DESC"),
    ("ix_ledger_entries_reference", "ledger_entries", "company_id, reference_id"),
    ("ix_inventory_movements_product_date", "inventory_movements", "company_id, product_id, date DESC"),
    ("ix_inventory_movements_reference", "inventory_movements", "company_id, reference_id"),
)


def upgrade() -> None:
    for name, table, columns in INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})")


def downgrade() -> None:
    for name, _table, _columns in INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
