"""Identify corporate issuers and retain both sides of the same BCS book."""
from alembic import op
import sqlalchemy as sa

revision = "0011_issuer_and_bid"
down_revision = "0010_selection_terms"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bond_instruments", sa.Column("issuer_inn", sa.String(10)))
    op.add_column("bond_instruments", sa.Column("issuer_name", sa.Text()))
    op.add_column("bond_instruments", sa.Column("security_type", sa.String(48)))
    op.create_index("ix_bond_instruments_issuer_inn", "bond_instruments", ["issuer_inn"])
    op.add_column("bond_ask_snapshots", sa.Column("bids", sa.JSON()))
    op.execute("UPDATE market_sync_states SET last_success = NULL WHERE key = 'registry:TQCB'")


def downgrade():
    op.drop_column("bond_ask_snapshots", "bids")
    op.drop_index("ix_bond_instruments_issuer_inn", table_name="bond_instruments")
    for column in ("security_type", "issuer_name", "issuer_inn"):
        op.drop_column("bond_instruments", column)
