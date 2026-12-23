"""Owner-confirmed remaining clean acquisition cost."""
from alembic import op
import sqlalchemy as sa

revision = "0004_confirmed_cost"
down_revision = "0003_portfolio"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("portfolio_confirmed_costs",
        sa.Column("position_key", sa.String(64), primary_key=True),
        sa.Column("quantity", sa.Numeric(), nullable=False),
        sa.Column("currency", sa.String(12), nullable=False),
        sa.Column("clean_cost", sa.Numeric(), nullable=False),
        sa.Column("history_fingerprint", sa.String(64), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False))


def downgrade():
    op.drop_table("portfolio_confirmed_costs")
