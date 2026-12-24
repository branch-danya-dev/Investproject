import test from 'node:test';
import assert from 'node:assert/strict';
import { purchaseBody, confirmationBody, brokerConnection, brokerLabels } from '../.test-build/orderReviews.js';
import { parseInfo } from '../.test-build/health.js';

const now = Date.parse('2026-12-24T11:00:00+03:00');
const expires_at = new Date(now + 10000).toISOString();
const access = { unlocked: true, expires_at, generation: 'grant' };
const review = { id: 'one', status: 'checked', terms: 'conditions', expires_at,
  created_at: new Date(now - 1000).toISOString(), result: { total: '795.80' },
  item: { board: 'TQOB', lots: 1, ask_pct: '79' } };
const gate = { configured: true, online: true, armed: true, epoch: 'session', boards: ['TQOB'],
  account_revision: 'account', armed_at: new Date(now - 2000).toISOString(), orders: [], busy: false };

test('only an explicitly armed, fresh single buy can produce a broker command', () => {
  assert.deepEqual(purchaseBody(review, access, 'account', now, gate), {
    action: 'send_limit_day_buy', epoch: 'session', generation: 'grant', account_revision: 'account',
    review_id: 'one', terms: 'conditions', confirm: true,
  });
  for (const change of [{online:false}, {configured:false}, {armed:false}, {epoch:null}, {busy:true},
    {boards:['TQCB']}, {account_revision:'other'}, {armed_at:expires_at}, {orders:[{active:true}]},
    {orders:[{review_id:review.id}]}]) {
    assert.equal(purchaseBody(review, access, 'account', now, {...gate, ...change}), null);
  }
  assert.equal(purchaseBody(review, access, 'account', now+10000, gate), null);
  assert.equal(purchaseBody(review, null, 'account', now, gate), null);
});

test('broker submissions cannot become local approvals or be resubmitted', () => {
  for (const extra of [{real_order:true}, {confirmation:{status:'confirmed'}}]) {
    assert.equal(purchaseBody({...review, ...extra}, access, 'account', now, gate), null);
    assert.equal(confirmationBody({...review, ...extra}, access, 'account', now), null);
  }
});

test('uncertainty, active, terminal and partial fills have distinct names', () => {
  const keys = ['queued','unknown','accepted','open','partial','filled','cancelled','rejected','cancelling','blocked'];
  assert.equal(new Set(keys.map(k => brokerLabels[k])).size, keys.length);
  assert.ok(keys.every(k => brokerLabels[k]));
  const info = {name:'Investment App', version:'0.11', stage:'M11', environment:'local',trading_enabled:true};
  assert.deepEqual(parseInfo(info),info);
  assert.equal(parseInfo({...info, trading_enabled:'true'}),null);
});

test('account connectivity is separate from local storage and order permission', () => {
  assert.equal(brokerConnection({...gate, configured:false}), 'Отправка отключена');
  assert.equal(brokerConnection({...gate, online:false}), 'Связь со счётом не подтверждена');
  assert.equal(brokerConnection({...gate, armed:false, boards:[]}), 'Счёт подтверждён');
});
