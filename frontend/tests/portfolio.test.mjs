import test from 'node:test';
import assert from 'node:assert/strict';
import { amount, fixedAmount, operationAmount, statusLabel } from '../.test-build/portfolioFormat.js';

test('period return and FIFO amounts distinguish exact zero, small losses and missing data', () => {
  assert.equal(fixedAmount(null), 'Недоступно');
  assert.equal(fixedAmount('0.00000000', '%'), '0,00%');
  assert.equal(fixedAmount('-0.004', '%'), '> −0,01%');
  assert.equal(fixedAmount('-100.0000', '%'), '−100,00%');
  assert.equal(fixedAmount('1000.425'), '1\u202f000,43 ₽');
  assert.equal(fixedAmount('9999999999999999.995'), '10\u202f000\u202f000\u202f000\u202f000\u202f000,00 ₽');
});

test('decimal prices and balances stay exact and missing amounts remain unknown', () => {
  assert.equal(amount('19.4050', 'RUB'), '19,405 RUB');
  assert.equal(amount('901234567890123456.0100'), '901234567890123456,01');
  assert.equal(amount('0.00'), '0');
  assert.equal(amount(null, 'RUB'), 'Недоступно');
});

test('pending amounts are unsigned and confirmed movements use the sign from the API', () => {
  const row = { amount: '15.00', currency: 'RUB', confirmed_flow: null };
  assert.equal(operationAmount(row), '15 RUB');
  assert.equal(statusLabel('InProgress'), 'В обработке');
  assert.equal(operationAmount({ ...row, confirmed_flow: '-15.00' }), '-15 RUB');
  assert.equal(operationAmount({ ...row, confirmed_flow: '15.00' }), '+15 RUB');
  assert.equal(statusLabel('Unverified'), 'Unverified');
});
