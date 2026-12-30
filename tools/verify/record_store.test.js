// Run with node --test tools/verify/record_store.test.js
'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const scripts = ['00-config.js', '10-store.js'].map(filename =>
  new vm.Script(readFileSync(join(__dirname, '../../frontend/src/js', filename), 'utf8'), { filename }));

function boot(data = new Map()) {
  const localStorage = {
    getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value)
  };
  const window = { localStorage, location: new URL('https://example.test/') };
  const context = vm.createContext({ window, URLSearchParams });
  for (const script of scripts) script.runInContext(context);
  return window.VTN;
}

const audioDataURL = 'data:audio/wav;base64,YQ==';
const saved = {
  id: 'tone', owner: 'member', status: 'done', mode: 'audio-only', sync: 'synced',
  scope: 'private', requestedScope: 'private', reviewStatus: 'ready', updatedAt: 2,
  audioUrl: '/api/records/tone/audio', transcriptionStatus: 'unavailable'
};

test('quota eviction protects both draft and pending audio across reload', () => {
  const data = new Map();
  const { config, store } = boot(data);
  for (const status of ['draft', 'pending']) {
    store.records.save({ id: status, status, audioDataURL, createdAt: 1 });
  }
  store.records.save({ ...saved, audioDataURL, createdAt: 2 });
  config.storageLimitChars = 1; // force audio and record eviction passes
  store.records.save({ id: 'new', status: 'draft', audioDataURL });
  const { records } = boot(data).store;
  assert.equal(records.get(saved.id), null);
  for (const id of ['draft', 'pending', 'new']) {
    assert.equal(records.get(id).audioDataURL, audioDataURL);
  }
});

test('an incomplete or unrelated server row cannot complete a local recording', () => {
  for (const status of ['draft', 'pending']) {
    const { records } = boot().store;
    records.save({ id: saved.id, owner: saved.owner, status, updatedAt: 1, audioDataURL });
    for (const change of [
      { owner: 'other' }, { scope: 'public' }, { requestedScope: 'family' },
      { audioUrl: null }, { audioUrl: '/api/records/another/audio' }, { formalText: 'unexpected' },
      { transcriptionStatus: 'available' }, { reviewStatus: undefined }, { mode: 'online' }
    ]) {
      assert.equal(records.merge([{ ...saved, ...change }]), 0);
      assert.equal(records.get(saved.id).status, status);
      assert.equal(records.get(saved.id).audioDataURL, audioDataURL);
    }
    assert.equal(records.merge([saved]), 1);
    assert.equal(records.get(saved.id).sync, 'synced');
    assert.equal(records.get(saved.id).audioDataURL, audioDataURL);
  }
});

test('current and legacy private recordings ignore defaults and old sharing overrides', () => {
  const data = new Map();
  const { KEYS, store } = boot(data);
  store.records.merge([saved, { ...saved, id: 'legacy', mode: 'offline', transcriptPending: true }]);
  data.set(KEYS.scopes, JSON.stringify({ legacy: 'public', tone: 'community' }));
  const restored = boot(data).store;
  restored.setScopePreset('public');
  for (const id of ['legacy', 'tone']) {
    const rec = restored.records.get(id);
    assert.equal(restored.records.isAudioOnly(rec), true);
    assert.equal(restored.scopeOf(rec), 'private');
    assert.equal(restored.setScope(rec, 'family'), null);
    assert.equal(restored.records.get(id).scope, 'private');
  }
});

test('review requires nonblank formal or raw transcript text', () => {
  const { hasTranscript } = boot().store.records;
  assert.equal(hasTranscript(saved), false);
  assert.equal(hasTranscript({ rawText: '   ', formalText: '\n' }), false);
  assert.equal(hasTranscript({ rawText: 'sample' }), true);
  assert.equal(hasTranscript({ formalText: 'sample' }), true);
});
