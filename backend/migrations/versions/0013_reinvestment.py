"""One opt-in planning policy and its reconciliation boundary per verified account."""
from alembic import op
import sqlalchemy as sa

revision = "0013_reinvestment"
down_revision = "0012_selection_rules"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("portfolio_reinvestment_policy",
                    sa.Column("account_tag", sa.String(64), primary_key=True),
                    sa.Column("revision", sa.String(32), nullable=False),
                    sa.Column("enabled", sa.Boolean(), nullable=False),
                    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("baseline", sa.String(64), nullable=False),
                    sa.Column("settings", sa.JSON(), nullable=False),
                    sa.Column("rule_digest", sa.String(64)))


def downgrade():
    op.drop_table("portfolio_reinvestment_policy")
