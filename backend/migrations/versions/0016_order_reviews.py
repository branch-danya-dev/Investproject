"""Store local purchase reviews independently from both portfolios."""
from alembic import op
import sqlalchemy as sa

revision = "0016_order_reviews"
down_revision = "0015_virtual_portfolios"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("portfolio_order_reviews",
                    sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("account_tag", sa.String(64), nullable=False, index=True),
                    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True, index=True),
                    sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
                    sa.Column("snapshot", sa.JSON(), nullable=False),
                    sa.Column("result", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("portfolio_order_reviews")
