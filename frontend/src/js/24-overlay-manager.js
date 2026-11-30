/* =============================================================================
 * 24-overlay-manager — 全局單例彈層管理器
 * -----------------------------------------------------------------------------
 * 任何時刻只允許一個彈層可見。所有 open() 統一經 requestOpen() 進場：
 * 先關閉既有彈層、等待關閉動畫結束，再打開新彈層，避免雙重遮罩與 z-index 混亂。
 *
 * 職責：
 *   - 註冊各彈層的 close() 與 DOM 選擇器（isOpen 由選擇器即時判定）
 *   - 互斥切換、ESC 統一關閉、文件級滾動鎖
 *   - 發出 vtn:modal-open / vtn:modal-switching / vtn:modals-cleared 事件
 * ========================================================================== */

(function () {
  'use strict';

  var VTN = window.VTN;
  var U = VTN.util;

  var registry = {};
  var order = [];
  var switching = false;
  var locked = false;
  var lastActive = null;

  function emit(name, detail) {
    if (U && U.emit) U.emit(name, detail || {});
  }

  function isOpen(id) {
    var reg = registry[id];
    if (!reg) return false;
    if (typeof reg.isOpen === 'function') return !!reg.isOpen();
    if (reg.selector) return !!document.querySelector(reg.selector);
    return false;
  }

  function openIds() {
    return order.filter(isOpen);
  }

  function waitMs(ids) {
    var max = 0;
    ids.forEach(function (id) {
      var reg = registry[id];
      max = Math.max(max, reg && reg.animMs ? reg.animMs : 260);
    });
    return max + 40;
  }

  function closeOne(id, reason) {
    var reg = registry[id];
    if (!reg || typeof reg.close !== 'function') return;
    try {
      reg.close(reason || 'manager');
    } catch (err) {
      if (window.console) console.error('[overlay] close', id, err);
    }
  }

  function closeAll(reason) {
    var ids = openIds();
    if (!ids.length) return Promise.resolve(false);
    switching = true;
    ids.forEach(function (id) { closeOne(id, reason || 'manager'); });
    return new Promise(function (resolve) {
      window.setTimeout(function () {
        switching = false;
        sync();
        resolve(true);
      }, waitMs(ids));
    });
  }

  function closeActive(reason) {
    var ids = openIds();
    if (!ids.length) return Promise.resolve(false);
    var id = ids[ids.length - 1];
    closeOne(id, reason || 'escape');
    return new Promise(function (resolve) {
      window.setTimeout(function () { sync(); resolve(true); }, waitMs([id]));
    });
  }

  /* 非同步進場：關完其他彈層才呼叫 opener，回傳 Promise<openerResult> */
  function requestOpen(id, opener) {
    var reg = registry[id];
    if (!reg) return opener();

    var others = openIds().filter(function (x) { return x !== id; });
    if (!others.length) {
      var result = opener();
      switching = false;
      sync();
      emit('vtn:modal-open', { id: id });
      return result;
    }

    switching = true;
    emit('vtn:modal-switching', { from: others, to: id });
    others.forEach(function (x) { closeOne(x, 'switch'); });

    return new Promise(function (resolve) {
      window.setTimeout(function () {
        var result = opener();
        switching = false;
        sync();
        emit('vtn:modal-open', { id: id, switchedFrom: others });
        resolve(result);
      }, waitMs(others));
    });
  }

  /* 同步進場：給必須立刻拿到 controller 的 dialog 使用。
     舊層立即開始淡出，新層以 delayShow 延遲揭示，視覺上仍是一次只見一層。 */
  function requestOpenSync(id, opener) {
    var others = openIds().filter(function (x) { return x !== id; });
    if (others.length) {
      emit('vtn:modal-switching', { from: others, to: id });
      others.forEach(function (x) { closeOne(x, 'switch'); });
    }
    var result = opener();
    sync();
    emit('vtn:modal-open', { id: id, switchedFrom: others });
    return result;
  }

  function register(id, spec) {
    registry[id] = Object.assign({ animMs: 260 }, spec || {});
    if (order.indexOf(id) === -1) order.push(id);
  }

  function sync() {
    var ids = openIds();
    var active = ids.length ? ids[ids.length - 1] : null;

    if (active !== lastActive) {
      if (active) emit('vtn:modal-active', { id: active });
      else emit('vtn:modals-cleared', {});
      lastActive = active;
    }

    var shouldLock = ids.length > 0;
    if (shouldLock === locked) return;
    locked = shouldLock;
    /* 只有確認沒有任何彈層留在 DOM，才解除文件級滾動鎖 */
    document.body.style.overflow = locked ? 'hidden' : '';
  }

  function init() {
    var host = document.getElementById('appShell') || document.body;

    /* 各模組的 ESC / 遮罩點擊會自行 close()，用 MutationObserver 事後收口狀態，
       不必逐個修改既有模組。 */
    if (window.MutationObserver) {
      var observer = new MutationObserver(function () { sync(); });
      observer.observe(host, {
        attributes: true,
        attributeFilter: ['class', 'hidden'],
        childList: true,
        subtree: true
      });
    }

    document.addEventListener('keydown', function (event) {
      if (event.key !== 'Escape' || switching) return;
      if (!openIds().length) return;
      event.preventDefault();
      closeActive('escape');
    }, true);

    sync();
  }

  VTN.overlay = {
    register: register,
    isOpen: isOpen,
    openIds: openIds,
    active: function () {
      var ids = openIds();
      return ids.length ? ids[ids.length - 1] : null;
    },
    requestOpen: requestOpen,
    requestOpenSync: requestOpenSync,
    closeOne: closeOne,
    closeAll: closeAll,
    closeActive: closeActive,
    sync: sync,
    init: init
  };
})();
