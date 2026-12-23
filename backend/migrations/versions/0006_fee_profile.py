"""Local, account-bound purchase fee preference. Never stores broker credentials."""
from alembic import op
import sqlalchemy as sa


revision = "0006_fee_profile"
down_revision = "0005_bond_math"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("portfolio_fee_profile",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_tag", sa.String(64), nullable=False),
        sa.Column("revision", sa.String(32), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("plan", sa.String(24)),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_table("portfolio_fee_profile")
