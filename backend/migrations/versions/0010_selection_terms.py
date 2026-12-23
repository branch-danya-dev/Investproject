"""Keep registry terms for screening before requesting fresh cards and books."""
from alembic import op
import sqlalchemy as sa


revision = "0010_selection_terms"
down_revision = "0009_bcs_calendar"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bond_instruments", sa.Column("bond_type", sa.Text()))
    op.add_column("bond_instruments", sa.Column("registry_maturity", sa.String(10)))
    op.add_column("bond_instruments", sa.Column("registry_currency", sa.String(12)))
    # Trigger one regular registry load to fill the new fields on existing installs.
    op.execute("UPDATE market_sync_states SET last_success = NULL WHERE key = 'registry:TQOB'")


def downgrade():
    for column in ("registry_currency", "registry_maturity", "bond_type"):
        op.drop_column("bond_instruments", column)
