import test from 'node:test';
import assert from 'node:assert/strict';
import { criteria, gradeLabel, reasonLabel, remainingSeconds } from '../.test-build/selection.js';

const input = { budget: '12 345,67', minimum: '9,50', fee: '', maturity: '2030-01-01', goal: 'yield' };

const limits = { agency: 'expert', grade: 'AA-', turnover: '1 000 000', cap: '50 000,01', spread: '0,125', depth: '3' };
test('corporate comparison uses a single scale and exact monetary limits', () => {
  assert.deepEqual(criteria({ ...input, corporate: limits }, 0).corporate, {
    agency: 'expert', minimum_rating: 'AA-', min_turnover: '1000000', min_depth: 3,
    max_spread_pct: '0.125', issuer_cap: '50000.01' });
  assert.equal(gradeLabel('expert', 'AA-'), 'ruAA-');
  assert.equal(gradeLabel('acra', 'AA-'), 'AA-(RU)');
});

test('no implicit risk tolerance, fractional depth or cross-agency fallback', () => {
  for (const change of [{ agency: '' }, { grade: '' }, { grade: 'ruAA-' }, { cap: '0' }, { spread: '-1' },
    { turnover: '' }, { depth: '3,5' }, { depth: '0' }, { spread: '200,01' }]) {
    assert.throws(() => criteria({ ...input, corporate: { ...limits, ...change } }, 0));
  }
  assert.match(reasonLabel('rating_withdrawn'), /отзыв/);
});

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
