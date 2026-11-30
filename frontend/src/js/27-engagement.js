/* =============================================================================
 * 27-engagement — 感謝 / 收藏 / 分享 / 回饋條
 * -----------------------------------------------------------------------------
 * 所有寫入先經 10-store，API 部分先用 mock，方便在沒有後端時驗證完整互動。
 * ========================================================================== */

(function () {
  'use strict';

  var VTN = window.VTN;
  var U = VTN.util;

  function t(key, vars) { return VTN.i18n.t(key, vars); }

  function storyId(story) {
    return story && (story.id || story.storyId);
  }

  function isWeChat() {
    return /MicroMessenger/i.test(window.navigator.userAgent || '');
  }

  function canonicalUrl(story) {
    var id = storyId(story);
    var base = window.location.origin + window.location.pathname;
    return base + '#stories?story=' + encodeURIComponent(id || '');
  }

  function findRecord(id) {
    if (!VTN.store || !VTN.store.records || !VTN.store.records.all) return null;
    var records = VTN.store.records.all() || [];
    for (var i = 0; i < records.length; i += 1) {
      if (records[i].id === id) return records[i];
    }
    return null;
  }

  function isOwner(story) {
    var session = VTN.store.session();
    var me = String((session && session.email) || VTN.store.ownerId() || '').toLowerCase();
    if (!me) return false;
    var record = findRecord(storyId(story));
    if (record && record.owner) return String(record.owner).toLowerCase() === me;
    var owner = (story && (story.ownerId || story.owner || story.authorId || story.author || story.tellerId || story.teller));
    return owner ? String(owner).toLowerCase() === me : false;
  }

  function resolveStory(id) {
    if (VTN.stories && VTN.stories.get) return VTN.stories.get(id);
    return null;
  }

  /* ---------------- Mock API（等待後端對接） ---------------- */

  function requestToggle(kind, id, value) {
    // TODO: 替換真實接口：POST /api/engagement/{kind} { storyId: id, value: value }
    return new Promise(function (resolve, reject) {
      window.setTimeout(function () {
        if (!id) { reject(new Error('missing story id')); return; }
        resolve(!!value);
      }, 220);
    });
  }

  function requestFavorites() {
    // TODO: 替換真實接口：GET /api/favorites，返回 [{ id, title, cover, invalid, at }]
    return Promise.resolve(VTN.store.engagement.favorites());
  }

  function requestFeedback(id) {
    // TODO: 替換真實接口：GET /api/stories/{id}/feedback-count
    return Promise.resolve(VTN.store.engagement.feedbackOf(id));
  }

  /* ---------------- 通用複製 ---------------- */

  function copyText(text) {
    if (window.navigator.clipboard && window.isSecureContext) {
      return window.navigator.clipboard.writeText(text).then(function () { return true; }, function () { return legacyCopy(text); });
    }
    return Promise.resolve(legacyCopy(text));
  }

  function legacyCopy(text) {
    try {
      var box = document.createElement('textarea');
      box.value = text;
      box.setAttribute('readonly', 'readonly');
      box.style.position = 'fixed';
      box.style.opacity = '0';
      document.body.appendChild(box);
      box.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(box);
      return !!ok;
    } catch (e) {
      return false;
    }
  }

  /* ---------------- 分享 ---------------- */

  function shareStory(story) {
    var url = canonicalUrl(story);
    var payload = {
      title: story.title || '',
      text: (story.summary || story.formalText || '').slice(0, 160),
      url: url
    };
    if (window.navigator.share) {
      window.navigator.share(payload).catch(function (err) {
        if (err && err.name === 'AbortError') return;
        openShareSheet(story);
      });
      return;
    }
    openShareSheet(story);
  }

  function openShareSheet(story) {
    var url = canonicalUrl(story);
    var body = U.node('div', { class: 'share-sheet' });

    if (isWeChat()) {
      var guide = U.node('div', { class: 'share-sheet__wechat' });
      guide.appendChild(U.node('p', {
        class: 'share-sheet__guide-title', 'data-i18n': 'share.wechat.title', text: t('share.wechat.title')
      }));
      guide.appendChild(U.node('p', {
        class: 'share-sheet__guide-body', 'data-i18n': 'share.wechat.body', text: t('share.wechat.body')
      }));
      body.appendChild(guide);
    }

    var copy = U.node('button', {
      class: 'vtn-btn vtn-btn--solid share-sheet__copy', type: 'button',
      'data-i18n': 'share.copy', text: t('share.copy')
    });
    copy.innerHTML = '<i class="fa-solid fa-link" aria-hidden="true"></i><span>' +
      U.escapeHtml(t('share.copy')) + '</span>';
    copy.addEventListener('click', function () {
      copyText(url).then(function (ok) {
        VTN.ui.toast(t(ok ? 'share.copied' : 'engage.action.fail'), ok ? 'success' : 'error');
      });
    });
    body.appendChild(copy);

    var channels = U.node('div', { class: 'share-sheet__channels' });
    var wa = U.node('a', {
      class: 'share-sheet__channel',
      href: 'https://wa.me/?text=' + encodeURIComponent((story.title || '') + ' ' + url),
      target: '_blank', rel: 'noopener'
    });
    wa.innerHTML = '<i class="fa-brands fa-whatsapp" aria-hidden="true"></i><span>' +
      U.escapeHtml(t('share.whatsapp')) + '</span>';
    var fb = U.node('a', {
      class: 'share-sheet__channel',
      href: 'https://www.facebook.com/sharer/sharer.php?u=' + encodeURIComponent(url),
      target: '_blank', rel: 'noopener'
    });
    fb.innerHTML = '<i class="fa-brands fa-facebook" aria-hidden="true"></i><span>' +
      U.escapeHtml(t('share.facebook')) + '</span>';
    channels.appendChild(wa);
    channels.appendChild(fb);
    body.appendChild(channels);

    VTN.ui.dialog({
      titleKey: 'share.title',
      body: body,
      actions: [{ labelKey: 'common.close', kind: 'quiet' }]
    });
  }

  /* ---------------- 感謝 / 收藏按鈕 ---------------- */

  function buttonMarkup(kind, value, busy) {
    if (busy) {
      return '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i><span>' +
        U.escapeHtml(t('engage.loading')) + '</span>';
    }
    if (kind === 'thanks') {
      return '<i class="' + (value ? 'fa-solid' : 'fa-regular') + ' fa-heart" aria-hidden="true"></i><span>' +
        U.escapeHtml(t(value ? 'engage.thanked' : 'engage.thanks')) + '</span>';
    }
    return '<i class="' + (value ? 'fa-solid' : 'fa-regular') + ' fa-bookmark" aria-hidden="true"></i><span>' +
      U.escapeHtml(t(value ? 'engage.favorited' : 'engage.favorite')) + '</span>';
  }

  function actionButton(story, kind) {
    var id = storyId(story);
    var button = U.node('button', {
      class: 'story-actions__btn story-actions__btn--' + kind,
      type: 'button'
    });
    var busy = false;

    function render() {
      var value = kind === 'thanks' ? VTN.store.engagement.isThanked(id) : VTN.store.engagement.isFavorite(id);
      button.setAttribute('aria-pressed', value ? 'true' : 'false');
      button.setAttribute('aria-busy', busy ? 'true' : 'false');
      button.setAttribute('aria-label', t(kind === 'thanks' ? 'engage.thanksAria' : 'engage.favoriteAria', { title: story.title || '' }));
      button.classList.toggle('is-active', !!value);
      button.disabled = busy;
      button.innerHTML = buttonMarkup(kind, value, busy);
    }

    render();

    button.addEventListener('click', function () {
      if (busy) return;
      var previous = kind === 'thanks' ? VTN.store.engagement.isThanked(id) : VTN.store.engagement.isFavorite(id);
      var next = !previous;
      busy = true;
      render();
      requestToggle(kind, id, next).then(function () {
        if (kind === 'thanks') VTN.store.engagement.setThanked(id, next);
        else VTN.store.engagement.setFavorite(id, next, { title: story.title || '', at: new Date().toISOString() });
        busy = false;
        render();
      }).catch(function () {
        busy = false;
        render();
        VTN.ui.toast(t('engage.action.fail'), 'error');
      });
    });

    U.on('vtn:lang-changed', render);
    U.on('vtn:engagement-changed', function (detail) {
      if (detail && detail.id === id) render();
    });
    return button;
  }

  function shareButton(story) {
    var button = U.node('button', {
      class: 'story-actions__btn story-actions__btn--share', type: 'button',
      'aria-label': t('engage.shareAria', { title: story.title || '' })
    });
    button.innerHTML = '<i class="fa-solid fa-share-nodes" aria-hidden="true"></i><span>' +
      U.escapeHtml(t('engage.share')) + '</span>';
    button.addEventListener('click', function () { shareStory(story); });
    U.on('vtn:lang-changed', function () {
      button.innerHTML = '<i class="fa-solid fa-share-nodes" aria-hidden="true"></i><span>' +
        U.escapeHtml(t('engage.share')) + '</span>';
    });
    return button;
  }

  function actionRow(story) {
    var row = U.node('div', { class: 'story-actions' });
    row.setAttribute('role', 'group');
    row.setAttribute('aria-label', t('engage.share'));
    row.appendChild(actionButton(story, 'thanks'));
    row.appendChild(actionButton(story, 'favorite'));
    row.appendChild(shareButton(story));
    return row;
  }

  /* ---------------- 講者回饋條 / 我的故事角標 ---------------- */

  function feedbackBar(story) {
    if (!isOwner(story)) return null;
    var bar = U.node('div', { class: 'story-feedback-bar' });
    function render() {
      var count = VTN.store.engagement.feedbackOf(storyId(story));
      var text = count === 0 ? t('engage.feedback.empty') : (count > 999 ? '999+' : t('engage.feedback.count', { n: count }));
      bar.innerHTML = '<i class="fa-regular fa-comment-dots" aria-hidden="true"></i><span>' +
        U.escapeHtml(text) + '</span>';
    }
    render();
    U.on('vtn:engagement-changed', function (detail) {
      if (detail && detail.id === storyId(story)) render();
    });
    U.on('vtn:lang-changed', render);
    return bar;
  }

  function badgeText(id) {
    var n = VTN.store.engagement.isThanked(id) ? 1 : 0;
    var m = VTN.store.engagement.isFavorite(id) ? 1 : 0;
    if (n + m === 0) return '';
    return t('engage.badge', { n: n, m: m });
  }

  /* ---------------- 我的收藏 ---------------- */

  function favoritesList() {
    var map = VTN.store.engagement.favorites();
    return Object.keys(map || {}).map(function (id) {
      var meta = map[id] || {};
      var story = resolveStory(id);
      var invalid = !story || story.deleted === true || story.status === 'private' || story.scope === 'private';
      var type = (story && VTN.stories && VTN.stories.storyTypeOf)
        ? VTN.stories.storyTypeOf(story)
        : (meta.storyType || 'other');
      var icon = (story && VTN.stories && VTN.stories.typeIcon)
        ? VTN.stories.typeIcon(type)
        : (meta.icon || 'fa-landmark');
      return {
        id: id,
        title: meta.title || (story && story.title) || id,
        cover: meta.cover || (story && story.cover) || '',
        teller: meta.teller || (story && story.teller) || '',
        type: type || 'other',
        icon: icon || 'fa-landmark',
        invalid: !!invalid,
        at: meta.at || ''
      };
    });
  }

  function openFavorites() {
    var body = U.node('div', { class: 'favorite-list' });
    var dialogController = null;
    var initialCount = favoritesList().length;

    function render() {
      body.textContent = '';
      var items = favoritesList();
      if (dialogController && dialogController.setSubtitle) {
        dialogController.setSubtitle(t('favorite.count', { n: items.length }));
      }

      if (!items.length) {
        var empty = U.node('div', { class: 'favorite-empty' });
        empty.innerHTML = '<i class="fa-regular fa-box-open" aria-hidden="true"></i>' +
          '<p data-i18n="favorite.empty">' + U.escapeHtml(t('favorite.empty')) + '</p>';
        body.appendChild(empty);
        return;
      }

      items.forEach(function (item) {
        var row = U.node('article', {
          class: 'favorite-card' + (item.invalid ? ' is-invalid' : '')
        });

        var cover = U.node('span', {
          class: 'favorite-card__cover story-item__cover--' + item.type
        });
        if (item.cover) {
          cover.appendChild(U.node('img', { src: item.cover, alt: '' }));
        } else {
          cover.innerHTML = '<i class="fa-solid ' + U.escapeHtml(item.icon) + '" aria-hidden="true"></i>';
        }
        row.appendChild(cover);

        var info = U.node('div', { class: 'favorite-card__info' });
        info.appendChild(U.node('h3', { class: 'favorite-card__title', text: item.title }));

        if (item.invalid) {
          var badge = U.node('span', {
            class: 'favorite-card__badge', 'data-i18n': 'favorite.invalid', text: t('favorite.invalid')
          });
          info.appendChild(badge);
        } else if (item.teller) {
          var teller = U.node('p', { class: 'favorite-card__teller' });
          teller.appendChild(U.node('span', { text: t('favorite.teller') }));
          teller.appendChild(document.createTextNode(' · '));
          teller.appendChild(U.node('span', { text: item.teller }));
          info.appendChild(teller);
        }
        row.appendChild(info);

        var remove = U.node('button', {
          class: 'favorite-card__remove', type: 'button',
          'aria-label': t('favorite.removeAria', { title: item.title }),
          'data-i18n-aria': 'favorite.removeAria'
        });
        remove.innerHTML = '<i class="fa-solid fa-trash-can" aria-hidden="true"></i>';
        remove.addEventListener('click', function (event) {
          event.stopPropagation();
          if (row.classList.contains('is-removing')) return;
          row.classList.add('is-removing');
          window.setTimeout(function () {
            VTN.store.engagement.setFavorite(item.id, false);
            VTN.ui.toast(t('favorite.removed'), 'success');
            render();
          }, 300);
        });
        row.appendChild(remove);

        if (!item.invalid) {
          row.setAttribute('tabindex', '0');
          row.setAttribute('role', 'button');
          row.setAttribute('aria-label', t('favorite.openAria', { title: item.title }));

          function openStory() {
            if (row.classList.contains('is-removing')) return;
            if (dialogController) dialogController.close('open-story');
            VTN.router.go('stories', { story: item.id });
            /* 路由器只在帶 t 參數時才會呼叫 select()；這裡補上，確保詳情抽屜一定打開。 */
            if (VTN.stories && VTN.stories.select) {
              VTN.stories.select(item.id, { updateUrl: false, source: 'favorites' });
            }
          }

          row.addEventListener('click', openStory);
          row.addEventListener('keydown', function (event) {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault();
              openStory();
            }
          });
        }

        body.appendChild(row);
      });
    }

    render();
    dialogController = VTN.ui.dialog({
      className: 'vtn-modal--favorites',
      titleKey: 'favorite.title',
      subtitleKey: 'favorite.count',
      subtitleVars: { n: initialCount },
      body: body,
      i18nRefresh: render,
      actions: [{ labelKey: 'common.close', kind: 'quiet' }]
    });
    render();
    U.on('vtn:lang-changed', render);
  }

  VTN.engagement = {
    actionButton: actionButton,
    actionRow: actionRow,
    feedbackBar: feedbackBar,
    badgeText: badgeText,
    favoritesList: favoritesList,
    openFavorites: openFavorites,
    shareStory: shareStory,
    isOwner: isOwner,
    requestFavorites: requestFavorites,
    requestFeedback: requestFeedback
  };
})();
