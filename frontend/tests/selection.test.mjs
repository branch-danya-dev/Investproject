import test from 'node:test';
import assert from 'node:assert/strict';
import { criteria, reasonLabel, remainingSeconds } from '../.test-build/selection.js';

const input = { budget: '12 345,67', minimum: '9,50', fee: '', maturity: '2030-01-01', goal: 'yield' };

test('selection preserves kopecks, distinguishes confirmed profile and zero fee', () => {
  assert.deepEqual(criteria(input, 1), { budget: '12345.67', min_annual_pct: '9.50', fee_pct: null,
    maturity_by: input.maturity, goal: 'yield', page: 1 });
  assert.equal(criteria({ ...input, fee: '0' }, 0).fee_pct, '0');
});

test('selection needs explicit limits and goal', () => {
  for (const change of [{ minimum: '' }, { goal: '' }, { budget: '0' }, { budget: '10.001' }, { fee: '-1' }]) {
    assert.throws(() => criteria({ ...input, ...change }, 0));
  }
  assert.match(reasonLabel('stale_book'), /устарел/);
  assert.match(reasonLabel('held'), /позиция/);
  assert.doesNotMatch(reasonLabel('sensitive upstream message'), /sensitive/);
});

test('prices expire by the timestamp of the oldest relevant book', () => {
  const expiry = '2030-01-01T10:00:00+03:00';
  assert.equal(remainingSeconds(expiry, Date.parse('2030-01-01T06:59:56.100Z')), 3);
  assert.equal(remainingSeconds(expiry, Date.parse('2030-01-01T07:00:00Z')), 0);
  assert.equal(remainingSeconds(expiry, Date.parse('2030-01-01T07:00:01Z')), 0);
});
