"""M3.2: persistent market data."""
from alembic import op
import sqlalchemy as sa

revision = '0002_market_storage'
down_revision = '0001_foundation'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('bond_issues', sa.Column('isin', sa.String(12), primary_key=True),
                    sa.Column('name', sa.Text(), nullable=False))
    op.create_table('bond_instruments',
        sa.Column('secid', sa.String(36), primary_key=True), sa.Column('board', sa.String(4), primary_key=True),
        sa.Column('isin', sa.String(12), sa.ForeignKey('bond_issues.isin'), nullable=False),
        sa.Column('name', sa.Text(), nullable=False), sa.Column('active', sa.Boolean()),
        sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False))
    op.create_index('ix_bond_instruments_isin', 'bond_instruments', ['isin'])
    def identity():
        return [sa.Column('secid', sa.String(36), primary_key=True), sa.Column('board', sa.String(4), primary_key=True)]
    def reference():
        return sa.ForeignKeyConstraint(['secid', 'board'], ['bond_instruments.secid', 'bond_instruments.board'])
    op.create_table('bond_snapshots', *identity(),
        *[sa.Column(n, sa.Numeric()) for n in ('nominal', 'nominal_on_settlement', 'accrued_interest',
          'min_price_step', 'last_price_pct', 'exchange_yield_pct', 'coupon_percent', 'coupon_amount')],
        sa.Column('face_currency', sa.String(12)), sa.Column('settlement_currency', sa.String(12)),
        sa.Column('lot_size', sa.Integer()), sa.Column('next_coupon', sa.String(10)),
        sa.Column('maturity_date', sa.String(10)), sa.Column('source', sa.String(40), nullable=False),
        sa.Column('source_time', sa.String(40)), reference())
    op.create_table('bond_schedule_events', *identity(), sa.Column('event_key', sa.String(64), primary_key=True),
        sa.Column('kind', sa.String(20), nullable=False), sa.Column('event_date', sa.String(10)),
        sa.Column('amount', sa.Numeric()), sa.Column('currency', sa.String(12)),
        sa.Column('raw', sa.JSON(), nullable=False), reference())
    op.create_table('bond_quote_samples', *identity(), sa.Column('fingerprint', sa.String(64), primary_key=True),
        sa.Column('price', sa.Numeric()), sa.Column('yield_pct', sa.Numeric()),
        sa.Column('source', sa.String(40), nullable=False), sa.Column('source_time', sa.String(40)),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=False), reference())
    op.create_table('market_sync_states', sa.Column('key', sa.String(100), primary_key=True),
        sa.Column('source', sa.String(40), nullable=False), sa.Column('last_success', sa.DateTime(timezone=True)),
        sa.Column('source_time', sa.String(40)), sa.Column('last_attempt', sa.DateTime(timezone=True)),
        sa.Column('result', sa.String(24), nullable=False), sa.Column('error', sa.String(80)),
        sa.Column('incomplete', sa.Boolean(), nullable=False))


def downgrade():
    for name in ('market_sync_states', 'bond_quote_samples', 'bond_schedule_events', 'bond_snapshots', 'bond_instruments', 'bond_issues'):
        op.drop_table(name)
