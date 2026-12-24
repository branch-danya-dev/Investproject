import test from 'node:test';
import assert from 'node:assert/strict';
import { current, issuerWeights, priced, scenarioBody } from '../.test-build/desk.js';

const now = Date.parse('2026-12-24T11:00:00Z');
const until = new Date(now + 10000).toISOString();
const row = { book_at: new Date(now - 20000).toISOString(), board: 'TQOB', total: '1001', fee: '0',
  accrued: '1', annual_pct: '10', ask_pct: '100' };

test('expired or missing prices, incomplete quotes and clock errors cannot produce advice', () => {
  assert.ok(priced(row, until, now));
  assert.equal(current(until, now + 10000), false);
  for (const [change, expiry] of [[{}, null], [{}, 'invalid'], [{}, new Date(now).toISOString()],
    [{ fee: null }, until], [{ ask_pct: '0' }, until], [{ book_at: new Date(now - 30000).toISOString() }, until],
    [{ book_at: new Date(now + 5000).toISOString() }, until], [{ board: 'TQCB' }, until]]) {
    assert.equal(priced({ ...row, ...change }, expiry, now), false);
  }
  const corporate = { rating: 'AA', spread_pct: '0.12', turnover: '12300' };
  assert.ok(priced({ ...row, board: 'TQCB', corporate }, until, now));
});

test('same issuer is grouped by identity, not display name, missing weights stay unknown', () => {
  const part = { issuer_id: 'a', issuer: 'A', share: '12.125' };
  assert.deepEqual(issuerWeights([part,part,{ ...part, issuer_id: 'b' }]).map(x => x.percent), [24.25,12.125]);
  assert.equal(issuerWeights([part,{ ...part, share: null }]), null);
  assert.equal(issuerWeights([{ ...part, issuer_id: null }]), null);
});

test('scenario preserves decimal strings, an unset fee is not zero', () => {
  const inputs = { monthly: '123456789012,01', annual: '12,5', reinvest: '100', fee: '' };
  assert.deepEqual(scenarioBody(5,inputs), { years:5, monthly:'123456789012.01', annual:'12.5', reinvest:'100', fee:null });
  for (const change of [{ monthly:'-1' },{ annual:'1e2' },{ fee:'0.001' },{ reinvest:'100,01' }])
    assert.equal(scenarioBody(1,{ ...inputs,...change }), null);
});
