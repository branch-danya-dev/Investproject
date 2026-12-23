"""Isolated manual execution gate and durable order journal."""
from alembic import op
import sqlalchemy as sa

revision = "0018_manual_orders"
down_revision = "0017_local_confirmations"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "portfolio_trading_gate",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("epoch", sa.String(32), nullable=False),
        sa.Column("account_tag", sa.String(64)),
        sa.Column("heartbeat", sa.DateTime(timezone=True)),
        sa.Column("boards", sa.JSON, nullable=False),
        sa.Column("generation", sa.String(32)),
        sa.Column("armed_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "portfolio_broker_orders",
        sa.Column("review_id", sa.String(64), sa.ForeignKey("portfolio_order_reviews.id"), primary_key=True),
        sa.Column("client_id", sa.String(36), unique=True, nullable=False),
        sa.Column("active_slot", sa.Integer, unique=True),
        sa.Column("account_tag", sa.String(64), index=True, nullable=False),
        sa.Column("epoch", sa.String(32), nullable=False),
        sa.Column("generation", sa.String(32), nullable=False),
        sa.Column("terms", sa.String(64), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True)),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True), index=True),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(48)),
        sa.Column("filled", sa.Integer),
        sa.Column("average", sa.String(48)),
        sa.Column("cancel_id", sa.String(36), unique=True),
        sa.Column("cancel_generation", sa.String(32)),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True)),
        sa.Column("cancel_attempted_at", sa.DateTime(timezone=True)),
        sa.Column("events", sa.JSON, nullable=False),
    )


def downgrade():
    op.drop_table("portfolio_broker_orders")
    op.drop_table("portfolio_trading_gate")
