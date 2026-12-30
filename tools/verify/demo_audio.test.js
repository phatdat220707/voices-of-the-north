// Run with node --test tools/verify/demo_audio.test.js
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { setImmediate: flush } = require('node:timers/promises');

const filename = path.resolve(__dirname, '../../frontend/src/js/40-recorder.js');
const recorder = new vm.Script(fs.readFileSync(filename, 'utf8'), { filename });
const sample = { id: 'example', audio: 'example.wav', rolePlayed: true };
const real = { id: 'interview', audio: 'interview.wav', rolePlayed: false };

function setup(t, catalogue) {
  const probes = [], routes = [], saves = [], notices = [], writes = [];
  const buttons = [];

  // Build the actual recorder and invoke its public API or the bound Listen button.
  function node(tag) {
    const classes = new Set();
    const el = Object.assign(new EventTarget(), {
      style: {}, appendChild() {}, setAttribute() {}, querySelector() { return null; },
      classList: {
        add: key => classes.add(key), remove: key => classes.delete(key),
        contains: key => classes.has(key)
      }
    });
    if (tag === 'button') buttons.push(el);
    return el;
  }

  class Audio {
    constructor() { probes.push(this); }
    removeAttribute() {}
    load() {}
  }
  const VTN = {
    config: {},
    util: { node, escapeHtml: String, uid: () => 'local-id' },
    i18n: { t: key => key },
    api: {
      base: () => '', viewerHeaders: () => ({}), health: async () => ({}),
      records: { sync: async rec => writes.push(rec.id) }
    },
    ui: { toast: key => notices.push(key), renderStatus() {} },
    stories: { visible: () => catalogue.slice() },
    router: { go: (view, params) => routes.push([view, { ...params }]) },
    store: { records: {
      list: () => saves,
      save(record) { saves.push(record); return { record }; }
    } }
  };
  recorder.runInNewContext({
    window: { VTN, location: { hash: '#home' } },
    document: Object.assign(new EventTarget(), { body: node('body'), getElementById: () => null }),
    URL, Audio, setTimeout, clearTimeout, clearInterval,
    fetch: async (url, options = {}) => {
      if ((options.method || 'GET') !== 'GET') writes.push(url);
      return { ok: false };
    }
  });
  t.after(() => assert.deepEqual(writes, [], 'demo must never upload a recording'));
  VTN.recorder.open();
  const listen = () => buttons.find(btn => btn.innerHTML?.includes('rec.listenDemo'))
    .dispatchEvent(new Event('click'));
  return { ...VTN.recorder, listen, probes, routes, saves, notices };
}

test('demo skips missing and broken audio and prefers a playable role-play story', async t => {
  const app = setup(t, [real, { id: 'text', audio: ' ', rolePlayed: true },
    { id: 'broken', audio: 'missing.wav', rolePlayed: true }, sample]);
  const done = app.runDemo();
  assert.equal(app.probes[0].src, 'missing.wav');
  app.probes[0].onerror();
  await flush();
  assert.equal(app.probes[1].src, sample.audio);
  assert.equal(app.saves.length, 0);
  app.probes[1].oncanplay();
  assert.equal(await done, true);
  assert.equal(app.saves.length, 1);
  const record = app.saves[0];
  assert.equal(record.storyId, sample.id);
  assert.equal(record.audioUrl, sample.audio);
  assert.equal(record.source, 'demo');
  assert.equal(record.sync, 'local');
  assert.equal(record.scope, 'private');
  assert.deepEqual(app.routes, [['recording', { tab: 'done' }]]);
});

test('Listen previews the playable story without creating a record', async t => {
  const app = setup(t, [sample]);
  app.listen();
  assert.deepEqual(app.routes, []);
  app.probes[0].oncanplay();
  await flush();
  assert.deepEqual(app.routes, [['stories', { story: sample.id, t: 0 }]]);
  assert.deepEqual(app.saves, []);
});

test('a real story can only be previewed, never copied into a demo', async t => {
  const app = setup(t, [real]);
  const done = app.runDemo();
  app.probes[0].oncanplay();
  assert.equal(await done, true);
  assert.deepEqual(app.routes, [['stories', { story: real.id, t: 0 }]]);
  assert.deepEqual(app.saves, []);
});

test('no audio leaves the recorder open with an honest message', async t => {
  const catalogue = [{ id: 'text' }];
  const app = setup(t, catalogue);
  assert.equal(await app.runDemo(), false);
  assert.deepEqual(app.notices, ['rec.demoMissing']);
  assert.deepEqual(app.probes, []);
  catalogue.push(sample);
  app.listen();
  assert.equal(app.probes[0].src, sample.audio);
  app.probes[0].onerror();
  await flush();
  assert.deepEqual(app.notices, ['rec.demoMissing', 'rec.demoMissing']);
  assert.deepEqual(app.routes, []);
  assert.deepEqual(app.saves, []);
});

test('a story withdrawn while loading is no longer eligible', async t => {
  const catalogue = [sample];
  const app = setup(t, catalogue);
  const done = app.runDemo();
  catalogue.length = 0;
  app.probes[0].oncanplay();
  assert.equal(await done, false);
  assert.deepEqual(app.notices, ['rec.demoMissing']);
  assert.deepEqual(app.routes, []);
  assert.deepEqual(app.saves, []);
});

test('closing and reopening cancels an outstanding probe', async t => {
  const app = setup(t, [sample]);
  const done = app.runDemo();
  app.close();
  app.open();
  assert.equal(await done, false);
  assert.equal(app.probes[0].oncanplay, null);
  assert.deepEqual(app.notices, []);
  assert.deepEqual(app.routes, []);
  assert.deepEqual(app.saves, []);
});
