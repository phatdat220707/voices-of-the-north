/* =============================================================================
 * 98-overlay-bindings — 把所有彈層接入單例管理器
 * -----------------------------------------------------------------------------
 * 以「包裝對外 open() + 註冊 close()/DOM 選擇器」的方式接入，
 * 不改动各模組內部的 ESC / 遮罩點擊邏輯，降低回歸風險。
 * ========================================================================== */

(function () {
  'use strict';

  var VTN = window.VTN;
  var O = VTN.overlay;
  if (!O) return;

  function wrapOpen(obj, key, id) {
    if (!obj || typeof obj[key] !== 'function') return;
    var raw = obj[key];
    obj[key] = function () {
      var self = this;
      var args = arguments;
      return O.requestOpen(id, function () { return raw.apply(self, args); });
    };
  }

  /* 故事詳情抽屜（close 動畫 430ms） */
  O.register('storyDetail', {
    selector: '#storySheet.is-open',
    close: function () { VTN.sheet.close('overlay-switch'); },
    animMs: 430
  });
  wrapOpen(VTN.sheet, 'open', 'storyDetail');

  /* 多媒體全屏 */
  O.register('media', {
    selector: '#mediaOverlay:not([hidden])',
    close: function () { VTN.media.close(); },
    animMs: 0
  });
  wrapOpen(VTN.media, 'open', 'media');

  /* 首次引導 */
  O.register('onboarding', {
    selector: '#vtnOnboard:not([hidden])',
    close: function () { VTN.onboard.close(); },
    animMs: 0
  });
  wrapOpen(VTN.onboard, 'open', 'onboarding');

  /* 錄音抽屜 */
  O.register('recorder', {
    selector: '.vtn-rec-overlay.is-open',
    close: function () { VTN.recorder.close(); },
    animMs: 260
  });
  wrapOpen(VTN.recorder, 'open', 'recorder');

  /* AI 問答面板 */
  O.register('assistant', {
    selector: '.vtn-ai-root.is-open',
    close: function () { VTN.assistant.close(); },
    animMs: 280
  });
  wrapOpen(VTN.assistant, 'open', 'assistant');

  /* 發起提問抽屜 */
  O.register('askQuestion', {
    selector: '#askLayer.is-open',
    close: function () { VTN.askStory.close(); },
    animMs: 320
  });
  wrapOpen(VTN.askStory, 'open', 'askQuestion');
  /* 提問詳情卡已在 openQuestion() 內部呼叫 requestOpen('askCard')，此處只註冊 */

  O.register('askCard', {
    selector: '#askQuestionCard.is-open',
    close: function () { VTN.askStory.closeCard(); },
    animMs: 260
  });

  /* 通用 dialog：必須同步回傳 controller，故用 requestOpenSync + delayShow */
  O.register('dialog', {
    selector: '.vtn-modal-mask.is-open',
    close: function () { VTN.ui.closeAll(); },
    animMs: 220
  });
  var rawDialog = VTN.ui.dialog;
  VTN.ui.dialog = function (opts) {
    var otherOpen = O.openIds().some(function (id) { return id !== 'dialog'; });
    var options = otherOpen ? Object.assign({}, opts || {}, { delayShow: 300 }) : opts;
    return O.requestOpenSync('dialog', function () {
      return rawDialog.call(VTN.ui, options);
    });
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', O.init);
  } else {
    O.init();
  }
})();
