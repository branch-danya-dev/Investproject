import test from 'node:test';
import assert from 'node:assert/strict';
import { compareInput, criteria, gradeLabel, namedRule, reasonLabel, remainingSeconds, restoreRule, spreadLabel } from '../.test-build/selection.js';

const input = { budget: '12 345,67', minimum: '9,50', fee: '', maturity: '2030-01-01', goal: 'yield' };

const limits = { agency: 'expert', grade: 'AA-', turnover: '1 000 000', cap: '50 000,01', spread: '0,125', depth: '3' };

const group = { name: 'Эмитенты', members: '0123456789, 1234567890', cap: '12 000,01' };
const grouped = { ...input, name: 'А', corporate: { ...limits, groups: [group] } };

test('named rules restore exact group, budget and fee without the current page or prices', () => {
  const saved = namedRule(grouped, 0);
  assert.deepEqual(saved.criteria.corporate.groups, [{ name: 'Эмитенты', inns: ['0123456789', '1234567890'], cap: '12000.01' }]);
  assert.equal(saved.criteria.fee_pct, null);
  assert.equal('page' in saved.criteria, false);
  assert.deepEqual(namedRule(restoreRule(saved), 2), saved);
  assert.equal(restoreRule(namedRule({ ...input, fee: '0' }, 0)).fee, '0');
});

test('group limits need a valid unique name, exact amount and distinct members', () => {
  for (const change of [{ members: '1234567890' }, { members: '1234567890,1234567890' },
    { members: '1234567890,abc' }, { cap: '0' }, { cap: '1,234' }, { name: ' ' }]) {
    assert.throws(() => namedRule({ ...input, corporate: { ...limits, groups: [{ ...group, ...change }] } }, 0));
  }
  assert.throws(() => namedRule({ ...input, corporate: { ...limits, groups: [group, group] } }, 0));
});

test('comparison submits all scenarios together on one page with no implicit fee override', () => {
  const data = compareInput([grouped, { ...grouped, name: 'Б', budget: '500' }], 2, 'account');
  assert.equal(data.account_revision, 'account');
  assert.equal(data.page, 2);
  assert.deepEqual(data.scenarios.map(s => s.criteria.budget), ['12345.67', '500']);
  assert.throws(() => compareInput([grouped, grouped], 0, null));
  assert.throws(() => compareInput([grouped, input], 0, null));
  assert.throws(() => compareInput(Array(5).fill(input), 0, null));
  assert.equal(compareInput([input], 0, null).scenarios[0].name, 'Сценарий 1');
});
test('issuer exclusions preserve leading zeros and apply once per issuer', () => {
  const corporate = { ...limits, exclude: '0123456789, 1234567890 0123456789' };
  assert.deepEqual(criteria({ ...input, corporate }, 0).corporate.excluded_inns, ['0123456789', '1234567890']);
  assert.throws(() => criteria({ ...input, corporate: { ...limits, exclude: 'bad' } }, 0));
});

test('spread display keeps differences across a one-hundredth threshold', () => {
  assert.equal(spreadLabel('0.009937881'), '< 0,00993789%');
  assert.equal(spreadLabel('0.01005176'), '0,01005176%');
  assert.equal(spreadLabel('0.00000000001'), '< 0,00000001%');
  assert.equal(spreadLabel('12.10000000'), '12,1%');
});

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
