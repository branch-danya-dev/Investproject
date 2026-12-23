"""Settlement context and a public, on-demand BCS ask snapshot."""
from alembic import op
import sqlalchemy as sa


revision = "0005_bond_math"
down_revision = "0004_confirmed_cost"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bond_snapshots", sa.Column("settlement_date", sa.String(10)))
    op.add_column("bond_snapshots", sa.Column("trading_status", sa.String(16)))
    op.create_table("bond_ask_snapshots",
        sa.Column("secid", sa.String(36), primary_key=True),
        sa.Column("board", sa.String(4), primary_key=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("source_time", sa.DateTime(timezone=True)),
        sa.Column("asks", sa.JSON()),
        sa.Column("error", sa.String(40)),
        sa.ForeignKeyConstraint(["secid", "board"], ["bond_instruments.secid", "bond_instruments.board"]))


def downgrade():
    op.drop_table("bond_ask_snapshots")
    op.drop_column("bond_snapshots", "trading_status")
    op.drop_column("bond_snapshots", "settlement_date")
