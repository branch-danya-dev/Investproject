"""Store the last checked calendar selection separately from market data."""
from alembic import op
import sqlalchemy as sa


revision = "0009_bcs_calendar"
down_revision = "0008_offer_date"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("bcs_offer_calendar",
                    sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("events", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("bcs_offer_calendar")
