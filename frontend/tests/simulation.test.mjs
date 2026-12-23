import test from 'node:test';
import assert from 'node:assert/strict';
import { simulationAction, simulationReason, progress } from '../.test-build/simulation.js';

const now = Date.parse('2026-12-24T10:00:00+03:00');
const plan = { simulation_id: 'ticket', expires_at: new Date(now + 10000).toISOString() };

test('only an unexpired server proposal exposes simulation', () => {
  assert.equal(simulationAction(null, [], now), 'no_plan');
  assert.equal(simulationAction({expires_at: plan.expires_at}, [], now), 'no_plan');
  assert.equal(simulationAction(plan, [], now), 'ready');
  assert.equal(simulationAction(plan, [], now + 9001), 'expired');
  assert.equal(simulationAction({...plan, expires_at: 'unknown'}, [], now), 'expired');
});
test('a submitted snapshot is never offered twice, including after reload', () => {
  for (const status of Object.keys(progress)) {
    assert.equal(simulationAction(plan, [{id: 'ticket', status}], now), 'recorded');
    assert.equal(simulationAction(plan, [{id: 'other', status}], now), 'ready');
  }
});
test('partial depth, moved prices, stale data and budget changes have separate messages', () => {
  const keys = ['insufficient_depth', 'above_limit', 'stale_book', 'plan_changed', 'line_budget'];
  assert.equal(new Set(keys.map(simulationReason)).size, keys.length);
  assert.ok(keys.every(key => simulationReason(key)));
});
