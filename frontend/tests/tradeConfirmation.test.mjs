import test from 'node:test';
import assert from 'node:assert/strict';
import { accessActive, confirmationBody, decisionState, tradeMessage } from '../.test-build/orderReviews.js';

const now = Date.parse('2026-12-24T11:00:00+03:00');
const expires_at = new Date(now + 10000).toISOString();
const access = { unlocked: true, expires_at, generation: 'scope' };
const review = { id: 'one', status: 'checked', terms: 'conditions', expires_at,
  result: { total: '795.80' }, item: { lots: 1, ask_pct: '79' } };

test('only an unlocked, current session can authorize a reviewed line', () => {
  assert.ok(accessActive(access, now));
  for (const grant of [null, {...access, unlocked:false}, {...access, generation:null}, {...access, expires_at:'?'}])
    assert.equal(confirmationBody(review, grant, 'account', now), null);
  assert.equal(confirmationBody(review, access, 'account', now + 10000), null);
});

test('one click binds the decision to account, session, draft and checked conditions', () => {
  assert.deepEqual(confirmationBody(review, access, 'account', now),
    { generation:'scope', account_revision:'account', review_id:'one', terms:'conditions', confirm:true });
  for (const change of [{terms:null}, {result:{}}, {result:{total:'1', reason:'error'}},
    {expires_at:'expired'}, {status:'pending'}, {status:'dismissed'}, {status:'blocked'}])
    assert.equal(confirmationBody({...review, ...change}, access, 'account', now), null);
});

test('a pending or recorded decision never exposes a second confirmation', () => {
  for (const status of ['confirmed','pending','blocked','expired']) {
    const row = {...review,confirmation:{status}};
    assert.equal(confirmationBody(row, access, 'account', now), null);
    assert.equal(decisionState(row, now + 11000), status === 'pending' ? 'expired' : status);
  }
});

test('price, funds, access and shared budget failures have separate explanations', () => {
  const messages = ['price_changed','insufficient_funds','limits_changed','approval_expired','shared_budget'].map(tradeMessage);
  assert.ok(messages.every(Boolean));
  assert.equal(new Set(messages).size, messages.length);
});
