"""Independent, account-scoped paper simulations only."""
from alembic import op
import sqlalchemy as sa

revision = "0014_simulations"
down_revision = "0013_reinvestment"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("portfolio_simulations",
                    sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("account_tag", sa.String(64), nullable=False, index=True),
                    sa.Column("account_revision", sa.String(32), nullable=False),
                    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("pending", sa.Boolean(), nullable=False, index=True),
                    sa.Column("plan", sa.JSON(), nullable=False),
                    sa.Column("results", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("portfolio_simulations")
