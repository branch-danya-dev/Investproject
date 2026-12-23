import test from 'node:test';
import assert from 'node:assert/strict';
import { blank, normalize, activity } from '../.test-build/virtual.js';

const variants = blank().variants.map(item => ({ ...item, rule: 'Облигации' }));
const draft = { capital: '999 999 999 999 999,91', limit: '1 500,50', variants };
const parse = (changes = {}) => normalize({ ...draft, ...changes }, ['Облигации']);

test('same principal and same rule can compare retaining and reinvesting coupons', () => {
  const clean = parse();
  assert.equal(clean.capital, '999999999999999.91');
  assert.equal(clean.limit, '1500.5');
  assert.deepEqual(clean.variants.map(item => item.reinvest_pct), ['0', '100']);
  assert.equal(parse({ variants: [{ ...variants[1], target: '003 500,25' }] }).variants[0].target, '3500.25');
});

test('reject invalid amounts, missing rules and equal variants with different formatting', () => {
  for (const capital of ['0', '-0.01', '1e3', '0.001', '']) assert.throws(() => parse({capital}));
  assert.throws(() => parse({limit: '0,00'}));
  assert.throws(() => parse({variants: blank().variants}));
  assert.throws(() => parse({variants: [variants[1], { ...variants[1], reinvest_pct: '100.00' }]}));
  assert.throws(() => parse({variants: [{...variants[1], reinvest_pct: '100.01'}]}));
});

test('a started book check remains visible when paused, and progress displays checked universe', () => {
  const row = { pending: false, status: { reason: 'searching', checked: 12, universe: 25 } };
  assert.match(activity(row, true), /12 из 25/);
  assert.match(activity(row, false), /паузе/);
  assert.match(activity({...row, pending: true}, false), /стаканы/);
});
