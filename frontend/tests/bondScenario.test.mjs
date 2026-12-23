import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formatted, rateLabel, scenario } from '../.test-build/bondScenario.js';

test('annual and period rates remain signed and round only in the label', () => {
  assert.equal(rateLabel('12.34500000'), '12,35%');
  assert.equal(rateLabel('-2.67499999'), '−2,67%');
  assert.equal(rateLabel('0'), '0,00%');
  assert.equal(rateLabel('0.00000001'), '< 0,01%');
  assert.equal(rateLabel('-0.0001'), '> −0,01%');
  assert.equal(rateLabel('-99.99999990'), '> −100,00%');
});

const fields = {source: 'manual', lots: '3', price: '98,401', budget: '12 345,67', fee: ''};

test('sends exact decimal strings, including explicit zero commissions', () => {
  assert.deepEqual(scenario(fields), {source: 'manual', lots: 3, price_pct: '98.401', budget: '12345.67', fee_pct: null});
  assert.equal(scenario({...fields, fee: '0'}).fee_pct, '0');
  assert.equal(scenario({...fields, source: 'bcs'}).price_pct, null);
  assert.equal(scenario({...fields, budget: ''}).budget, null);
});

test('rejects invalid quantities, price, budget and fee', () => {
  for (const bad of [{lots:'1.2'}, {lots:'0'}, {price:'0'}, {price:'2e3'}, {fee:'-1'}, {budget:'1,001'}])
    assert.throws(() => scenario({...fields, ...bad}));
});

test('preserves all significant decimals when displaying the cost breakdown', () => {
  assert.equal(formatted('1234.560000', 2), '1\u202f234,56');
  assert.equal(formatted('0.00000100', 2), '0,000001');
  assert.equal(formatted('0', 2), '0,00');
  assert.equal(formatted('99.001000'), '99,001');
});
