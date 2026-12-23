"""Independent virtual strategies, linked to M10 paper runs only."""
from alembic import op
import sqlalchemy as sa

revision = "0015_virtual_portfolios"
down_revision = "0014_simulations"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("virtual_portfolios",
                    sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("account_tag", sa.String(64), nullable=False, index=True),
                    sa.Column("experiment", sa.String(64), nullable=False),
                    sa.Column("ordinal", sa.Integer(), nullable=False),
                    sa.Column("config", sa.JSON(), nullable=False),
                    sa.Column("enabled", sa.Boolean(), nullable=False),
                    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("next_check", sa.DateTime(timezone=True), nullable=False, index=True),
                    sa.Column("status", sa.JSON(), nullable=False))
    op.add_column("portfolio_simulations", sa.Column("portfolio_id", sa.String(64), nullable=True))
    op.create_index("ix_portfolio_simulations_portfolio_id", "portfolio_simulations", ["portfolio_id"])


def downgrade():
    op.drop_index("ix_portfolio_simulations_portfolio_id", table_name="portfolio_simulations")
    op.drop_column("portfolio_simulations", "portfolio_id")
    op.drop_table("virtual_portfolios")
