"""Named selection rules for one verified broker account."""
from alembic import op
import sqlalchemy as sa

revision = "0012_selection_rules"
down_revision = "0011_issuer_and_bid"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("portfolio_selection_rules",
                    sa.Column("account_tag", sa.String(64), primary_key=True),
                    sa.Column("revision", sa.String(32), nullable=False),
                    sa.Column("rules", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("portfolio_selection_rules")
