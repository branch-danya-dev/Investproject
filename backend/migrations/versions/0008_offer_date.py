"""Keep the board offer date independent of the bondization schedule."""
from alembic import op
import sqlalchemy as sa


revision = "0008_offer_date"
down_revision = "0007_history_scope"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bond_snapshots", sa.Column("offer_date", sa.String(10), nullable=True))


def downgrade():
    op.drop_column("bond_snapshots", "offer_date")
