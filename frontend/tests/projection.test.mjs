import test from 'node:test';
import assert from 'node:assert/strict';
import { monthName, chart, firstMonth, warningLabel } from '../.test-build/projection.js';

const row = (current, added) => ({ before: { coupon: current }, added: { coupon: added }, events: [] });

test('month names stay on the original Moscow calendar across new year', () => {
  assert.equal(monthName('2026-12'), 'дек 2026');
  assert.equal(monthName('2027-01'), 'янв 2027');
});

test('one shared scale preserves decimal strings and leaves unknown payments unavailable', () => {
  assert.deepEqual(chart([row('0.075', '0.025'), row(null, '0.0800'), row('0', '0')], 'coupon'),
    [{ current: 75, extra: 25 }, { current: null, extra: 80 }, { current: 0, extra: 0 }]);
  assert.deepEqual(chart([row(null, '0')], 'coupon'), [{ current: null, extra: 0 }]);
  assert.ok(warningLabel('unknown_amount'));
});

test('monthly drilldown starts with new receipts and falls back to existing issues', () => {
  const withCoupon = { ...row('10', '0'), events: [{ kind: 'coupon' }] };
  const rows = [row('0', '0'), withCoupon];
  assert.equal(firstMonth(rows, 'coupon'), 1);
  assert.equal(firstMonth([...rows, row('0', '0.01')], 'coupon'), 2);
  assert.equal(firstMonth(rows, 'redemption'), 0);
});
