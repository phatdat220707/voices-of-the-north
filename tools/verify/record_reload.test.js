// Run with node --test tools/verify/record_reload.test.js (Node 20+).
'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { setImmediate: nextTurn } = require('node:timers/promises');
const vm = require('node:vm');

const scripts = ['65-account.js', '99-init.js'].map(filename =>
  new vm.Script(readFileSync(join(__dirname, '../../frontend/src/js', filename), 'utf8'), { filename }));
const member = { oidc: true, role: 'member', ownerId: 'google:one', email: 'one@example.test', expiresAt: 4102444800 };
const signedIn = { enabled: true, session: member };
const ready = { storage_ready: true };
const noop = () => {};

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function boot({ auth = signedIn, health = ready, cached = null, pull } = {}) {
  const state = { session: cached, pulls: [], writes: [], auth, health, pull };
  const init = { init: noop };
  const VTN = {
    util: { on: noop, emit: noop }, i18n: { ...init, t: key => key },
    settings: init, stories: init, about: init, router: init, map: init, config: {},
    recordings: { ...init, renderAll: noop }, assistant: { mount: noop, refresh: noop },
    ui: { bindStatus: noop, renderStatus: noop, toast: noop },
    store: {
      session: () => state.session,
      setSession: session => { state.session = session; },
      clearSession: () => { state.session = null; },
      records: { counts: () => ({}), migrate: noop, list: () => [
        { id: 'live', source: 'live', sync: 'failed', status: 'done' },
        { id: 'demo', source: 'demo', sync: 'failed', status: 'done' },
        { id: 'draft', source: 'live', sync: 'failed', status: 'pending' }
      ] }
    },
    api: {
      base: () => '', auth: { oidcStatus: async () => state.auth },
      health: async () => state.health,
      records: {
        pull: async () => { state.pulls.push(state.session?.email); return state.pull; },
        sync: async record => { state.writes.push(record.id); }
      }
    }
  };
  const context = vm.createContext({
    window: { VTN, addEventListener: noop, location: { hash: '' } },
    document: { getElementById: noop, addEventListener: noop },
    clearInterval: noop, setInterval: fn => { state.tick = fn; }
  });
  scripts.forEach(script => script.runInContext(context));
  assert.equal(context.window.VTN_READY, true);
  return state;
}

test('a restored or unchanged OIDC account pulls once before health and retries only eligible writes when ready', async () => {
  for (const cached of [null, member]) {
    const health = deferred();
    const state = boot({ cached, health: health.promise });
    await nextTurn();
    assert.deepEqual(state.pulls, [member.email]);
    assert.deepEqual(state.writes, []);
    health.resolve(ready);
    await nextTurn();
    assert.deepEqual(state.pulls, [member.email]);
    assert.deepEqual(state.writes, ['live']);
  }
});

test('health timing out before authentication does not suppress the first read or allow writes', async () => {
  const auth = deferred();
  const state = boot({ auth: auth.promise, health: Promise.reject(new Error('TIMEOUT')) });
  await nextTurn();
  assert.deepEqual(state.pulls, []);
  auth.resolve(signedIn);
  await nextTurn();
  assert.deepEqual(state.pulls, [member.email]);
  assert.deepEqual(state.writes, []);
});

test('a guest, expired cookie or failed status check cannot use cached credentials to pull or sync', async () => {
  for (const auth of [{ enabled: true, session: null }, { enabled: false }, null, 'error']) {
    const state = boot({ cached: member, auth: auth === 'error' ? Promise.reject(new Error('offline')) : auth });
    await nextTurn();
    assert.deepEqual(state.pulls, []);
    assert.deepEqual(state.writes, []);
  }
});

test('account switch during slow health blocks pending writes', async () => {
  const health = deferred();
  const state = boot({ health: health.promise });
  await nextTurn();
  state.session = { ...member, ownerId: 'google:two', email: 'two@example.test' };
  health.resolve(ready);
  await nextTurn();
  assert.deepEqual(state.pulls, [member.email]);
  assert.deepEqual(state.writes, []);
});

test('overlapping polls do not duplicate a pending pull, and the next poll retries a failed read', async () => {
  const pull = deferred();
  const state = boot({ pull: pull.promise, health: { storage_ready: false } });
  await nextTurn();
  assert.deepEqual(state.writes, []);
  state.health = ready;
  state.tick();
  await nextTurn();
  assert.deepEqual(state.pulls, [member.email]);
  pull.reject(new Error('read failed'));
  await nextTurn();
  state.pull = null;
  state.tick();
  await nextTurn();
  assert.deepEqual(state.pulls, [member.email, member.email]);
});

test('a legacy signed-in account still waits for storage, and local demo accounts never sync', async () => {
  for (const token of ['test-session', 'local-demo']) {
    const health = deferred();
    const cached = { email: member.email, role: 'member', token };
    const state = boot({ cached, auth: { enabled: false }, health: health.promise });
    await nextTurn();
    assert.deepEqual(state.pulls, []);
    health.resolve(ready);
    await nextTurn();
    assert.deepEqual(state.pulls, token === 'local-demo' ? [] : [member.email]);
    assert.deepEqual(state.writes, token === 'local-demo' ? [] : ['live']);
  }
});
