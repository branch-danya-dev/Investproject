"""Private approval credentials and one local decision per draft."""
from alembic import op
import sqlalchemy as sa

revision = "0017_local_confirmations"
down_revision = "0016_order_reviews"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("portfolio_trade_access",
                    sa.Column("account_tag", sa.String(64), primary_key=True),
                    sa.Column("password_hash", sa.Text(), nullable=False),
                    sa.Column("failures", sa.Integer(), nullable=False),
                    sa.Column("locked_until", sa.DateTime(timezone=True)),
                    sa.Column("session_digest", sa.String(64)),
                    sa.Column("generation", sa.String(32)),
                    sa.Column("revision", sa.String(32)),
                    sa.Column("viewer", sa.String(64)),
                    sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.create_table("portfolio_confirmations",
                    sa.Column("review_id", sa.String(64), sa.ForeignKey("portfolio_order_reviews.id"), primary_key=True),
                    sa.Column("generation", sa.String(32), nullable=False),
                    sa.Column("terms", sa.String(64), nullable=False),
                    sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("finished_at", sa.DateTime(timezone=True), index=True),
                    sa.Column("result", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("portfolio_confirmations")
    op.drop_table("portfolio_trade_access")
