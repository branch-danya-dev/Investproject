import test from 'node:test';
import assert from 'node:assert/strict';
import { blankStrategy, initialDraft, normalizeStrategy, planningMessage } from '../.test-build/reinvestment.js';

const limits = { ...blankStrategy, daily_limit: '12 345,67', purchase_limit: '1\u202f000,01' };

test('new periods require explicit limits and never carry previous opening cash forward', () => {
  const saved = { ...limits, opening: '2580', rule: 'Облигации' };
  assert.deepEqual(initialDraft(null, false), blankStrategy);
  assert.throws(() => normalizeStrategy(blankStrategy));
  assert.deepEqual(initialDraft(saved, false), { ...saved, opening: '0' });
  assert.equal(initialDraft(saved, true).opening, '2580');
  assert.equal(normalizeStrategy(limits).rule, null);
});

test('plan preserves kopecks and percentage precision without floating point arithmetic', () => {
  const input = { ...limits, deposits: '20,01', coupons: '100,00', opening: '999999999999999,99' };
  assert.deepEqual(normalizeStrategy(input), { ...input, deposits: '20.01', coupons: '100.00',
    opening: '999999999999999.99', daily_limit: '12345.67', purchase_limit: '1000.01' });
  assert.equal(input.deposits, '20,01');
});

test('rejects unknown, negative and out-of-range amounts or shares', () => {
  for (const change of [{ daily_limit: '0,00' }, { purchase_limit: '0' }, { opening: '-1' },
    { reserve: '1.001' }, { amortizations: '100,01' }, { redemptions: '' }, { coupons: '0.002' }, { deposits: '1e1' }]) {
    assert.throws(() => normalizeStrategy({ ...limits, ...change }));
  }
  for (const key of ['opening_changed', 'baseline_changed', 'rules_changed', 'cash', 'locked', 'no_budget'])
    assert.ok(planningMessage(key));
});

test('new strategies scan all issues and existing settings retain their previous scope', () => {
  const { search_mode, monthly_target, ...legacy } = limits;
  assert.equal(search_mode, 'all');
  assert.equal(monthly_target, '0');
  assert.equal(initialDraft(legacy, true).search_mode, 'group');
  assert.equal(initialDraft(legacy, true).monthly_target, '0');
  assert.equal(normalizeStrategy({ ...limits, rule: 'A', monthly_target: '1 234,05' }).monthly_target, '1234.05');
  assert.equal(normalizeStrategy({ ...limits, monthly_target: '' }).monthly_target, '0');
  assert.throws(() => normalizeStrategy({ ...limits, monthly_target: '1' }));
  for (const invalid of ['-2', '1e2', '0,001', '5.', 'lots']) {
    assert.throws(() => normalizeStrategy({ ...limits, rule: 'A', monthly_target: invalid }));
  }
});
