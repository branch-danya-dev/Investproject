"""M4 private portfolio and local authentication."""
from alembic import op
import sqlalchemy as sa

revision = "0003_portfolio"
down_revision = "0002_market_storage"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('portfolio_positions',
        sa.Column('key', sa.String(64), primary_key=True, nullable=False),
        sa.Column('ticker', sa.String(36), primary_key=False, nullable=False),
        sa.Column('board', sa.String(20), primary_key=False, nullable=False),
        sa.Column('exchange', sa.String(30), primary_key=False, nullable=False),
        sa.Column('settlement', sa.String(12), primary_key=False, nullable=False),
        sa.Column('instrument_type', sa.String(40), primary_key=False, nullable=False),
        sa.Column('quantity', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('locked_buy', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('locked_sell', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('locked_buy_value', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('locked_sell_value', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('reported_average', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('source_time', sa.String(40), primary_key=False, nullable=True),
    )
    op.create_table('portfolio_cash',
        sa.Column('key', sa.String(64), primary_key=True, nullable=False),
        sa.Column('currency', sa.String(12), primary_key=False, nullable=False),
        sa.Column('exchange', sa.String(30), primary_key=False, nullable=False),
        sa.Column('settlement', sa.String(12), primary_key=False, nullable=False),
        sa.Column('amount', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('locked', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('source_time', sa.String(40), primary_key=False, nullable=True),
    )
    op.create_table('portfolio_trades',
        sa.Column('key', sa.String(64), primary_key=True, nullable=False),
        sa.Column('ticker', sa.String(36), primary_key=False, nullable=False),
        sa.Column('board', sa.String(20), primary_key=False, nullable=False),
        sa.Column('side', sa.String(12), primary_key=False, nullable=False),
        sa.Column('date', sa.String(40), primary_key=False, nullable=False),
        sa.Column('quantity', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('price', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('price_currency', sa.String(12), primary_key=False, nullable=True),
        sa.Column('settlement_currency', sa.String(12), primary_key=False, nullable=True),
        sa.Column('accrued', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('volume', sa.Numeric(), primary_key=False, nullable=True),
    )
    op.create_index('ix_portfolio_trades_date', 'portfolio_trades', ['date'])
    op.create_table('portfolio_operations',
        sa.Column('key', sa.String(64), primary_key=True, nullable=False),
        sa.Column('kind', sa.String(40), primary_key=False, nullable=False),
        sa.Column('status', sa.String(40), primary_key=False, nullable=False),
        sa.Column('date', sa.String(40), primary_key=False, nullable=False),
        sa.Column('currency', sa.String(12), primary_key=False, nullable=True),
        sa.Column('amount', sa.Numeric(), primary_key=False, nullable=True),
        sa.Column('ticker', sa.String(36), primary_key=False, nullable=True),
    )
    op.create_index('ix_portfolio_operations_date', 'portfolio_operations', ['date'])
    op.create_table('portfolio_datasets',
        sa.Column('key', sa.String(30), primary_key=True, nullable=False),
        sa.Column('last_attempt', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('last_success', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('coverage_start', sa.String(40), primary_key=False, nullable=True),
        sa.Column('coverage_end', sa.String(40), primary_key=False, nullable=True),
        sa.Column('result', sa.String(24), primary_key=False, nullable=False),
        sa.Column('complete', sa.Boolean(), primary_key=False, nullable=False),
        sa.Column('error', sa.String(80), primary_key=False, nullable=True),
    )
    op.create_table('portfolio_control',
        sa.Column('id', sa.Integer(), primary_key=True, nullable=False),
        sa.Column('state', sa.String(20), primary_key=False, nullable=False),
        sa.Column('requested_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
    )
    op.create_table('portfolio_auth',
        sa.Column('id', sa.Integer(), primary_key=True, nullable=False),
        sa.Column('password_hash', sa.Text(), primary_key=False, nullable=False),
        sa.Column('failures', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('locked_until', sa.DateTime(timezone=True), primary_key=False, nullable=True),
    )
    op.create_table('portfolio_sessions',
        sa.Column('digest', sa.String(64), primary_key=True, nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
    )
    op.execute("INSERT INTO portfolio_control (id, state) VALUES (1, 'idle')")


def downgrade():
    op.drop_table('portfolio_sessions')
    op.drop_table('portfolio_auth')
    op.drop_table('portfolio_control')
    op.drop_table('portfolio_datasets')
    op.drop_table('portfolio_operations')
    op.drop_table('portfolio_trades')
    op.drop_table('portfolio_cash')
    op.drop_table('portfolio_positions')
