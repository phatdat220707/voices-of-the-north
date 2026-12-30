/* =============================================================================
 * 99-init — 啟動順序與連線狀態
 * ========================================================================== */

(function () {
  'use strict';

  var VTN = window.VTN;
  var U = VTN.util;
  var healthTimer = null;
  var pullingRemote = false;

  function syncPendingRecords() {
    var pending = VTN.store.records.list().filter(function (rec) {
      return rec.source !== 'demo' && rec.sync === 'failed' && rec.status === 'done';
    }).slice(0, 2);
    pending.forEach(function (rec) {
      VTN.api.records.sync(rec).then(function () {
        VTN.ui.toast(VTN.i18n.t('sync.recovered'), 'success');
      }).catch(function () { /* 仍然離線，保持本機 */ });
    });
  }

  function pullRemoteRecords() {
    if (pullingRemote) return Promise.resolve(null);
    pullingRemote = true;
    return VTN.api.records.pull().then(function (result) {
      return result;
    }).catch(function () {
      return null;
    }).then(function (result) {
      pullingRemote = false;
      return result;
    });
  }

  var SYNC_ONLY_KEYS = {
    audioUrl: true,
    sync: true,
    syncAt: true,
    syncError: true
  };

  function recordNeedsServerSync(detail) {
    if (!detail || detail.suppressSync || !detail.record || detail.record.sync !== 'synced') return false;
    var keys = Object.keys(detail.patch || {});
    if (!keys.length) return false;
    return keys.some(function (key) { return !SYNC_ONLY_KEYS[key]; });
  }

  function hasRecordSession(status) {
    var current = VTN.store.session();
    if (!status || !current || (current.role !== 'member' && current.role !== 'admin')) return false;
    if (status.enabled === false) return !current.oidc && !!current.token && current.token !== 'local-demo';
    var verified = status.session;
    return status.enabled === true && verified && verified.oidc && current.oidc &&
      verified.ownerId === current.ownerId && verified.role === current.role && verified.expiresAt === current.expiresAt;
  }

  function checkHealth(force, initial) {
    // Restore a verified account's list even if the independent health check times out.
    var auth = VTN.account.refreshOIDC().then(function (status) {
      if (initial && hasRecordSession(status) && status.enabled) pullRemoteRecords();
      return status;
    });
    return Promise.all([auth, VTN.api.health(force)]).then(function (results) {
      var status = results[0];
      var data = results[1];
      VTN.ui.renderStatus();
      if (VTN.assistant) VTN.assistant.refresh();
      if (data && data.storage_ready && hasRecordSession(status)) {
        syncPendingRecords();
        if (!initial || !status.enabled) pullRemoteRecords();
      }
      return data;
    }).catch(function () {
      VTN.ui.renderStatus();
      if (VTN.assistant) VTN.assistant.refresh();
      return null;
    });
  }

  function startHealthLoop() {
    clearInterval(healthTimer);
    healthTimer = setInterval(function () {
      if (document.hidden) return;
      checkHealth(true);
    }, 60000);
  }

  function boot() {
    try {
      VTN.i18n.init();
      VTN.settings.init();
      VTN.ui.bindStatus();

      VTN.stories.init();
      VTN.recordings.init();
      VTN.account.init();
      VTN.about.init();
      VTN.assistant.mount();
      VTN.router.init();
      VTN.map.init();
      if (VTN.onboard) VTN.onboard.init();

      checkHealth(true, true);
      startHealthLoop();

      window.addEventListener('online', function () {
        VTN.ui.toast(VTN.i18n.t('net.online'), 'success');
        checkHealth(true);
      });
      window.addEventListener('offline', function () {
        VTN.ui.toast(VTN.i18n.t('net.offline'), 'error');
        checkHealth(true);
      });
      document.addEventListener('visibilitychange', function () {
        if (!document.hidden) checkHealth(false);
      });
      U.on('vtn:lang-changed', function () {
        VTN.router.updateGreeting();
        VTN.stories.render();
        VTN.recordings.renderAll();
        VTN.about.render();
        VTN.ui.renderStatus();
      });
      U.on('vtn:record-updated', function (detail) {
        if (recordNeedsServerSync(detail)) {
          VTN.api.records.syncIfSynced(detail.record.id).catch(function () {
            VTN.ui.toast(VTN.i18n.t('sync.failed'), 'error');
          });
        }
      });

      window.VTN_READY = true;
      U.emit('vtn:ready', { version: VTN.config.version, apiBase: VTN.api.base() });
      if (window.console) {
        console.info('[VTN] ready', VTN.config.version, 'API:', VTN.api.base());
      }
    } catch (error) {
      if (window.console) console.error('[VTN] boot failed', error);
      VTN.ui.toast('啟動失敗：' + (error && error.message ? error.message : error), 'error');
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }

  VTN.boot = boot;
  VTN.refreshHealth = checkHealth;
  VTN.pullRemoteRecords = pullRemoteRecords;
})();
