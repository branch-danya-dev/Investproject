"""Bind replayed history to a single verified account without guessing legacy ownership."""
from alembic import op
import sqlalchemy as sa


revision = "0007_history_scope"
down_revision = "0006_fee_profile"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("portfolio_trades", "portfolio_operations"):
        op.add_column(table, sa.Column("account_tag", sa.String(64), nullable=True))


def downgrade():
    for table in ("portfolio_trades", "portfolio_operations"):
        op.drop_column(table, "account_tag")
