import test from 'node:test';
import assert from 'node:assert/strict';
import { reviewChoices, reviewState } from '../.test-build/orderReviews.js';

const now = Date.parse('2026-12-24T11:00:00+03:00');
const plan = { expires_at: new Date(now + 10000).toISOString(),
  items: [{review_id: 'a'}, {review_id: 'b'}, {simulation_id: 'preview'}] };

test('offers only server-issued purchase reviews on a current plan', () => {
  assert.deepEqual(reviewChoices(null, [], now), []);
  assert.deepEqual(reviewChoices(plan, [], now), plan.items.slice(0, 2));
  assert.deepEqual(reviewChoices(plan, [], now + 9001), []);
  assert.deepEqual(reviewChoices({...plan, expires_at: 'unknown'}, [], now), []);
});
test('a dismissed or failed check cannot be queued again on the same line', () => {
  for (const status of ['dismissed', 'pending', 'checked', 'blocked', 'expired'])
    assert.deepEqual(reviewChoices(plan, [{id: 'b', status}], now), [plan.items[0]]);
});
test('the browser expires successful and pending snapshots without changing rejections', () => {
  for (const status of ['checked', 'pending']) {
    assert.equal(reviewState({...plan, status}, now), status);
    assert.equal(reviewState({...plan, status}, now + 10000), 'expired');
    assert.equal(reviewState({status}, now), 'expired');
  }
  assert.equal(reviewState({...plan, status: 'blocked'}, now + 10000), 'blocked');
  assert.equal(reviewState({...plan, status: 'dismissed'}, now + 10000), 'dismissed');
});
