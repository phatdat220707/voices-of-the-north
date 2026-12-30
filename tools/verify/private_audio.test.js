// Run with node --test tools/verify/private_audio.test.js (Node 20+).
'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { setImmediate: nextTurn } = require('node:timers/promises');
const vm = require('node:vm');

const frontend = join(__dirname, '../../frontend');
const api = new vm.Script(readFileSync(join(frontend, 'src/js/15-api.js'), 'utf8'), { filename: '15-api.js' });
const audioBase64 = readFileSync(join(frontend, 'assets/staging-sample.wav'), 'base64');
const member = { oidc: true, role: 'member', ownerId: 'google:one', email: 'one@example.test' };
const other = { ...member, ownerId: 'google:two', email: 'two@example.test' };
const draft = {
  id: 'REC-LOCAL', title: 'Test tone', createdAt: 12345, owner: member.ownerId,
  source: 'live', status: 'pending', sync: 'failed', errorCode: 'sttUnavailable',
  mime: 'audio/wav', durationSec: 2, durationSource: 'measured', consentRef: 'test-policy',
  audioDataURL: 'data:audio/wav;base64,' + audioBase64,
  scope: 'public', requestedScope: 'community', questionCard: { prompt: 'Local only' },
  attachments: ['local.jpg'], rawText: '', formalText: '', words: [], qaList: []
};
const saved = {
  id: draft.id, owner: member.ownerId, status: 'done', scope: 'private', requestedScope: 'private',
  mode: 'audio-only', transcriptionStatus: 'unavailable', reviewStatus: 'ready',
  audioUrl: '/api/records/' + draft.id + '/audio'
};
const confirmation = { ok: true, id: draft.id, record: saved };

function setup() {
  const state = {
    user: member, record: structuredClone(draft), posts: [], patches: [], timers: new Set(),
    status: () => Response.json({ session: member }),
    upload: () => Response.json(confirmation)
  };
  const store = {
    session: () => state.user,
    role: () => state.user?.role || 'visitor',
    ownerId: () => state.user?.ownerId || 'local',
    records: {
      get: id => id === state.record?.id ? state.record : null,
      patch(id, fields, options) {
        state.patches.push({ id, ...options });
        state.record = { ...state.record, ...fields };
        return state.record;
      }
    }
  };
  const VTN = { store, i18n: { t: key => key }, config: { apiBase: '' } };
  api.runInNewContext({
    window: { VTN }, location: new URL('https://app.example.test/'), URL, FormData,
    setTimeout(fn) { state.timers.add(fn); return fn; },
    clearTimeout(fn) { state.timers.delete(fn); },
    async fetch(path, options) {
      if (path === '/api/auth/oidc/status' && options.method === 'GET') return state.status();
      state.posts.push({ path, method: options.method, body: options.body && JSON.parse(options.body) });
      return state.upload();
    }
  });
  state.save = () => VTN.api.records.savePrivate(draft.id);
  state.config = VTN.config;
  return state;
}

async function startUpload(s) {
  let finish;
  s.upload = () => new Promise(resolve => { finish = resolve; });
  const saving = s.save();
  await nextTurn();
  assert.equal(s.posts.length, 1);
  return { saving, confirm: () => finish(Response.json(confirmation)) };
}

test('only a confirmed private save completes the draft, without sending local metadata', async () => {
  const s = setup();
  const { saving, confirm } = await startUpload(s);
  assert.deepEqual(s.record, draft);
  assert.equal(s.patches.length, 0);
  assert.deepEqual(s.posts, [{
    path: '/api/records', method: 'POST', body: {
      id: draft.id, title: draft.title, createdAt: draft.createdAt, source: 'live', status: 'done',
      mode: 'audio-only', transcriptionStatus: 'unavailable', scope: 'private', requestedScope: 'private',
      consentRef: draft.consentRef, mime: draft.mime, durationSec: 2, durationSource: 'measured', audioBase64
    }
  }]);
  confirm();
  const result = await saving;
  for (const [key, value] of Object.entries(saved)) assert.equal(result[key], value, key);
  assert.equal(result.sync, 'synced');
  assert.equal(result.errorCode, null);
  assert.deepEqual(s.patches, [{ id: draft.id, suppressSync: true }]);
  assert.equal(s.timers.size, 0);
});

test('missing audio, non-live records, wrong owners and guests cannot upload', async () => {
  for (const changes of [
    { audioDataURL: null }, { audioDataURL: 'data:audio/wav;base64,' },
    { audioDataURL: 'data:text/plain;base64,YQ==' }, { source: 'demo' },
    { status: 'done' }, { owner: other.ownerId }, { owner: 'local' }
  ]) {
    const s = setup();
    Object.assign(s.record, changes);
    if (changes.owner === 'local') s.user = null;
    await assert.rejects(s.save(), /NO_LOCAL_AUDIO/);
    assert.equal(s.posts.length, 0);
    assert.equal(s.patches.length, 0);
  }
});

test('an untrusted origin or expired/switched OIDC session blocks the POST', async () => {
  const crossOrigin = setup();
  crossOrigin.config.apiBase = 'https://different.example.test';
  await assert.rejects(crossOrigin.save(), /WRONG_ORIGIN/);
  assert.equal(crossOrigin.posts.length, 0);
  for (const session of [null, other]) {
    const s = setup();
    s.status = () => Response.json({ session });
    await assert.rejects(s.save(), /ACCOUNT_CHANGED/);
    assert.equal(s.posts.length, 0);
    assert.deepEqual(s.record, draft);
  }
});

test('HTTP errors and network failures keep the draft available for an explicit retry', async () => {
  for (const status of [403, 503, null]) {
    const s = setup();
    s.upload = () => {
      if (!status) throw new Error('network unavailable');
      return Response.json({ detail: 'failed' }, { status });
    };
    await assert.rejects(s.save(), status ? { status } : { code: 'NETWORK' });
    assert.deepEqual(s.record, draft);
    assert.equal(s.patches.length, 0);
    s.upload = () => Response.json(confirmation);
    assert.equal((await s.save()).sync, 'synced');
    assert.equal(s.posts.length, 2);
  }
});

test('a late response after timeout cannot change the pending recording', async () => {
  const s = setup();
  const { saving, confirm } = await startUpload(s);
  assert.equal(s.timers.size, 1);
  for (const expire of s.timers) expire();
  await assert.rejects(saving, { code: 'TIMEOUT' });
  confirm();
  await nextTurn();
  assert.deepEqual(s.record, draft);
  assert.equal(s.patches.length, 0);
});

test('HTTP 200 without matching owner, audio, scope and server state is insufficient', async () => {
  const mismatches = [
    { id: 'another' }, { owner: other.ownerId }, { status: 'pending' }, { scope: 'public' },
    { requestedScope: 'public' }, { reviewStatus: 'approved' }, { mode: 'online' },
    { transcriptionStatus: 'available' }, { audioUrl: null }, { audioUrl: '/api/records/other/audio' }
  ];
  for (const data of [
    null, {}, { ...confirmation, ok: false }, { ...confirmation, id: 'another' },
    ...mismatches.map(changes => ({ ...confirmation, record: { ...saved, ...changes } }))
  ]) {
    const s = setup();
    s.upload = () => Response.json(data);
    await assert.rejects(s.save(), /UNCONFIRMED_SAVE/);
    assert.deepEqual(s.record, draft);
    assert.equal(s.patches.length, 0);
  }
});

for (const phase of ['status', 'upload']) {
  test('account changes and deleted or replaced drafts during ' + phase + ' invalidate the save', async () => {
    for (const change of [
      s => { s.user = other; },
      s => { s.record = null; },
      s => { s.record = { ...draft, audioDataURL: 'data:audio/wav;base64,YQ==' }; },
      s => { s.record = { ...draft, status: 'done', mode: 'online' }; }
    ]) {
      const s = setup();
      const respond = s[phase];
      s[phase] = () => { change(s); return respond(); };
      await assert.rejects(s.save(), /DRAFT_CHANGED|ACCOUNT_CHANGED/);
      assert.equal(s.posts.length, phase === 'status' ? 0 : 1);
      assert.equal(s.patches.length, 0);
    }
  });
}

test('a concurrent pull that confirms the same private recording needs no second patch', async () => {
  const s = setup();
  s.record = { ...draft, status: 'draft', sync: 'local', errorCode: null };
  const { saving, confirm } = await startUpload(s);
  s.record = { ...s.record, ...saved, sync: 'synced' };
  confirm();
  assert.equal(await saving, s.record);
  assert.equal(s.patches.length, 0);
});
