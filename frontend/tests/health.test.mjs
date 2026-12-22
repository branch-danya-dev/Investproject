import test from 'node:test';
import assert from 'node:assert/strict';
import { parseHealth, parseInfo } from '../.test-build/health.js';

test('valid readiness', () => assert.equal(parseHealth(200, {status:'ok',database:'ok',schema:'current'}), 'ready'));
test('outdated migration', () => assert.equal(parseHealth(503, {status:'not_ready',database:'ok',schema:'outdated'}), 'schema'));
test('database unavailable', () => assert.equal(parseHealth(503, {status:'not_ready',database:'unavailable',schema:'unknown'}), 'database'));
test('malformed readiness fails closed', () => {
  for (const body of [null, {}, 'ok', {status:'ok'}, {status:'ok',database:'ok',schema:'outdated'}]) assert.equal(parseHealth(200, body), 'offline');
});
test('HTTP errors cannot be ready', () => assert.equal(parseHealth(500,{status:'ok',database:'ok',schema:'current'}),'offline'));
test('validated app info', () => {
  const info = {name:'Investment App',version:'0.1.0-m1',stage:'M1',environment:'local',trading_enabled:false};
  assert.deepEqual(parseInfo({...info,extra:'ignored'}),info);
  assert.equal(parseInfo({...info,trading_enabled:true}),null);
  assert.equal(parseInfo({name:'Investment App'}),null);
});
