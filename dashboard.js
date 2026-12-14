/* Progressive client enhancements for InterviewDigest (same-origin vanilla JS). */
(function () {
  'use strict';

  function initScrollMemory() {
    var list = document.querySelector('.article-list');
    var sidebar = document.querySelector('.feed-sidebar');
    if (list) {
      var listKey = 'id_scroll_list_' + (list.getAttribute('data-list-key') || 'default');
      var saved = sessionStorage.getItem(listKey);
      if (saved !== null) {
        list.scrollTop = parseInt(saved, 10) || 0;
      } else {
        var sel = list.querySelector('.article-row.selected');
        if (sel && sel.scrollIntoView) {
          sel.scrollIntoView({ block: 'nearest' });
        }
      }
      var saveList = function () {
        sessionStorage.setItem(listKey, String(list.scrollTop));
      };
      list.addEventListener('scroll', saveList, { passive: true });
      window.addEventListener('beforeunload', saveList);
    }
    if (sidebar) {
      var sideSaved = sessionStorage.getItem('id_scroll_sidebar');
      if (sideSaved !== null) {
        sidebar.scrollTop = parseInt(sideSaved, 10) || 0;
      }
      var saveSide = function () {
        sessionStorage.setItem('id_scroll_sidebar', String(sidebar.scrollTop));
      };
      sidebar.addEventListener('scroll', saveSide, { passive: true });
      window.addEventListener('beforeunload', saveSide);
    }
  }

  function initForms() {
    document.querySelectorAll('select.auto-submit').forEach(function (sel) {
      sel.addEventListener('change', function () {
        if (sel.form) sel.form.submit();
      });
    });
    document.addEventListener('submit', function (ev) {
      var form = ev.target;
      if (form && form.getAttribute) {
        var msg = form.getAttribute('data-confirm');
        if (msg && !window.confirm(msg)) {
          ev.preventDefault();
        }
      }
    });
  }

  function isTyping() {
    var el = document.activeElement;
    if (!el) return false;
    var tag = (el.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
  }

  function initShortcuts() {
    var dlg = document.getElementById('shortcut-dialog');
    var openBtn = document.getElementById('shortcut-help-btn');
    var closeBtn = document.getElementById('close-shortcut-btn');
    if (openBtn && dlg && dlg.showModal) {
      openBtn.addEventListener('click', function () {
        if (!dlg.open) dlg.showModal();
      });
    }
    if (closeBtn && dlg) {
      closeBtn.addEventListener('click', function () {
        dlg.close();
      });
    }
    if (!document.querySelector('.article-list')) return;

    document.addEventListener('keydown', function (ev) {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (ev.key === 'Escape') {
        if (dlg && dlg.open) {
          dlg.close();
          return;
        }
        if (isTyping() && document.activeElement.blur) {
          document.activeElement.blur();
          return;
        }
      }
      if (isTyping()) return;
      if (ev.key === '/') {
        var search = document.getElementById('search-input');
        if (search) {
          ev.preventDefault();
          search.focus();
          search.select();
        }
        return;
      }
      if (ev.key === '?') {
        if (dlg && dlg.showModal) {
          ev.preventDefault();
          if (dlg.open) dlg.close();
          else dlg.showModal();
        }
        return;
      }
      if (ev.key === 'j' || ev.key === 'k' || ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        var rows = Array.prototype.slice.call(document.querySelectorAll('.article-row'));
        if (!rows.length) return;
        var idx = rows.findIndex(function (r) { return r.classList.contains('selected'); });
        var delta = (ev.key === 'j' || ev.key === 'ArrowDown') ? 1 : -1;
        var nextIdx = idx < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, idx + delta));
        if (nextIdx !== idx || idx < 0) {
          var link = rows[nextIdx].querySelector('a.row-main');
          if (link && link.href) {
            ev.preventDefault();
            window.location.href = link.href;
          }
        }
      }
    });
  }

  function initLivePolling() {
    var box = document.querySelector('.task-sidebar');
    if (!box || box.getAttribute('data-busy') !== '1') return;
    var ep = box.getAttribute('data-episode-id') || '';
    var startedAt = box.getAttribute('data-started-at') || '';
    var elapsedEl = document.getElementById('task-elapsed');
    var logPre = document.getElementById('task-log-pre');
    var stateLabel = document.getElementById('task-state-label');

    function updateElapsed() {
      if (!elapsedEl || !startedAt) return;
      var startMs = Date.parse(startedAt);
      if (isNaN(startMs)) return;
      var sec = Math.max(0, Math.floor((Date.now() - startMs) / 1000));
      var mins = Math.floor(sec / 60);
      var rem = sec % 60;
      elapsedEl.textContent = mins > 0 ? ('已运行 ' + mins + ' 分 ' + rem + ' 秒') : ('已运行 ' + rem + ' 秒');
    }
    updateElapsed();
    var elapsedTimer = window.setInterval(updateElapsed, 1000);

    var pollTimer = window.setInterval(function () {
      var url = '/api/status' + (ep ? ('?episode=' + encodeURIComponent(ep)) : '');
      fetch(url, { headers: { 'Accept': 'application/json' } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data) return;
          if (logPre && typeof data.log === 'string') {
            var nearBottom = (logPre.scrollHeight - logPre.scrollTop - logPre.clientHeight) < 40;
            logPre.textContent = data.log;
            if (nearBottom) logPre.scrollTop = logPre.scrollHeight;
          }
          if (!data.busy) {
            window.clearInterval(pollTimer);
            window.clearInterval(elapsedTimer);
            if (stateLabel) stateLabel.textContent = '任务状态：已完成，正在刷新…';
            if (!isTyping()) {
              window.location.reload();
            }
          }
        })
        .catch(function () { /* Ignore transient network errors while polling */ });
    }, 2500);
  }

  function showToast(msg) {
    var toast = document.getElementById('toast-banner');
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.add('show');
    window.clearTimeout(toast._t);
    toast._t = window.setTimeout(function () {
      toast.classList.remove('show');
    }, 2600);
  }

  function initPreviewAndReader() {
    var shell = document.querySelector('.preview-shell');
    var copyRichBtn = document.getElementById('copy-rich-btn');
    var copyMdBtn = document.getElementById('copy-md-btn');
    var articleEl = document.getElementById('preview-article');
    var rawMdEl = document.getElementById('raw-markdown-source');

    function blobToDataUrl(blob) {
      return new Promise(function (resolve, reject) {
        var reader = new FileReader();
        reader.onloadend = function () { resolve(String(reader.result || '')); };
        reader.onerror = reject;
        reader.readAsDataURL(blob);
      });
    }

    function buildInlinedArticleHtml(rootNode) {
      var clone = rootNode.cloneNode(true);
      var imgs = Array.prototype.slice.call(clone.querySelectorAll('img[src]'));
      var targets = imgs.filter(function (img) {
        var src = img.getAttribute('src') || '';
        return src.indexOf('/draft-image/') === 0;
      });
      if (!targets.length) {
        return Promise.resolve(clone.innerHTML);
      }
      return Promise.all(targets.map(function (img) {
        return fetch(img.getAttribute('src'))
          .then(function (r) { return r.ok ? r.blob() : null; })
          .then(function (blob) { return blob ? blobToDataUrl(blob) : ''; })
          .then(function (dataUrl) {
            if (dataUrl) img.setAttribute('src', dataUrl);
          })
          .catch(function () {});
      })).then(function () { return clone.innerHTML; });
    }

    if (copyRichBtn && articleEl) {
      copyRichBtn.addEventListener('click', function () {
        var text = articleEl.innerText || '';
        if (navigator.clipboard && window.ClipboardItem) {
          buildInlinedArticleHtml(articleEl).then(function (html) {
            var item = new window.ClipboardItem({
              'text/html': new Blob([html], { type: 'text/html' }),
              'text/plain': new Blob([text], { type: 'text/plain' }),
            });
            return navigator.clipboard.write([item]);
          }).then(function () {
            showToast('已复制公众号富文本排版（含内嵌配图），可直接粘贴到公众号编辑器');
          }).catch(function () {
            fallbackCopyNode(articleEl);
          });
        } else {
          fallbackCopyNode(articleEl);
        }
      });
    }

    function fallbackCopyNode(node) {
      try {
        var range = document.createRange();
        range.selectNodeContents(node);
        var sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
        var ok = document.execCommand('copy');
        sel.removeAllRanges();
        showToast(ok ? '已复制公众号富文本排版' : '复制失败，请手动选中复制');
      } catch (e) {
        showToast('复制失败，请手动选中复制');
      }
    }

    if (copyMdBtn && rawMdEl) {
      copyMdBtn.addEventListener('click', function () {
        var md = rawMdEl.value || rawMdEl.textContent || '';
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(md).then(function () {
            showToast('已复制 Markdown 原文');
          }).catch(function () {
            showToast('复制失败，请点击下载 MD');
          });
        }
      });
    }

    var toggleBtn = document.getElementById('toggle-drawer-btn');
    var openImgBtn = document.getElementById('open-images-drawer-btn');
    var drawer = document.getElementById('preview-drawer');
    if (toggleBtn && shell) {
      toggleBtn.addEventListener('click', function () {
        var collapsed = shell.classList.toggle('drawer-collapsed');
        toggleBtn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
      });
    }

    if (drawer) {
      var tabs = drawer.querySelectorAll('.drawer-tab');
      var panels = drawer.querySelectorAll('.drawer-panel');
      function switchDrawerTab(name) {
        tabs.forEach(function (t) { t.classList.toggle('active', t.getAttribute('data-drawer-tab') === name); });
        panels.forEach(function (p) { p.classList.toggle('active', p.getAttribute('data-drawer-panel') === name); });
      }
      var queryDrawer = '';
      try {
        queryDrawer = new URLSearchParams(window.location.search).get('drawer') || '';
      } catch (e) {}
      var initialTab = queryDrawer || drawer.getAttribute('data-default-tab') || '';
      if (initialTab && drawer.querySelector('.drawer-tab[data-drawer-tab="' + initialTab + '"]')) {
        switchDrawerTab(initialTab);
      }
      tabs.forEach(function (t) {
        t.addEventListener('click', function () {
          switchDrawerTab(t.getAttribute('data-drawer-tab'));
        });
      });
      if (openImgBtn) {
        openImgBtn.addEventListener('click', function () {
          if (shell && shell.classList.contains('drawer-collapsed')) {
            shell.classList.remove('drawer-collapsed');
            if (toggleBtn) toggleBtn.setAttribute('aria-expanded', 'true');
          }
          switchDrawerTab('images');
        });
      }

      if (shell && shell.getAttribute('data-busy') === '1') {
        var previewEp = shell.getAttribute('data-episode-id') || '';
        var previewStartedAt = shell.getAttribute('data-started-at') || '';
        var pElapsedEl = document.getElementById('preview-task-elapsed');
        var pLogEl = document.getElementById('preview-task-log');
        var pStateEl = document.getElementById('preview-task-state');

        function updatePreviewElapsed() {
          if (!pElapsedEl || !previewStartedAt) return;
          var startMs = Date.parse(previewStartedAt);
          if (isNaN(startMs)) return;
          var sec = Math.max(0, Math.floor((Date.now() - startMs) / 1000));
          var mins = Math.floor(sec / 60);
          var rem = sec % 60;
          pElapsedEl.textContent = mins > 0 ? ('已运行 ' + mins + ' 分 ' + rem + ' 秒') : ('已运行 ' + rem + ' 秒');
        }
        updatePreviewElapsed();
        var pElapsedTimer = window.setInterval(updatePreviewElapsed, 1000);
        var pPollTimer = window.setInterval(function () {
          var url = '/api/status' + (previewEp ? ('?episode=' + encodeURIComponent(previewEp)) : '');
          fetch(url, { headers: { 'Accept': 'application/json' } })
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (data) {
              if (!data) return;
              if (pLogEl && typeof data.log === 'string') {
                pLogEl.textContent = data.log;
                pLogEl.scrollTop = pLogEl.scrollHeight;
              }
              if (!data.busy) {
                window.clearInterval(pPollTimer);
                window.clearInterval(pElapsedTimer);
                if (pStateEl) pStateEl.textContent = '配图任务已完成，正在刷新…';
                if (!isTyping()) {
                  window.location.href = window.location.pathname + '?drawer=images';
                }
              }
            })
            .catch(function () {});
        }, 2500);
      }

      if (shell) {
        var draftKey = 'id_chk_' + (shell.getAttribute('data-draft-key') || 'default');
        var savedChk = {};
        try { savedChk = JSON.parse(localStorage.getItem(draftKey) || '{}'); } catch (e) { savedChk = {}; }
        drawer.querySelectorAll('.check-item').forEach(function (cb) {
          var cid = cb.getAttribute('data-chk-id');
          if (cid && savedChk[cid]) cb.checked = true;
          cb.addEventListener('change', function () {
            if (!cid) return;
            savedChk[cid] = cb.checked;
            try { localStorage.setItem(draftKey, JSON.stringify(savedChk)); } catch (e) {}
          });
        });
      }

      drawer.querySelectorAll('.anchor-jump').forEach(function (btn) {
        btn.addEventListener('click', function () {
          var phrase = btn.getAttribute('data-phrase') || '';
          switchDrawerTab('original');
          var input = document.getElementById('orig-search-input');
          if (input) {
            input.value = phrase;
            runOrigSearch(phrase);
          }
        });
      });
    }

    var origBody = document.getElementById('orig-body');
    var origInput = document.getElementById('orig-search-input');
    var origPrev = document.getElementById('orig-prev-btn');
    var origNext = document.getElementById('orig-next-btn');
    var origCount = document.getElementById('orig-match-count');
    var origRawParas = [];
    var currentMatches = [];
    var matchIndex = -1;

    if (origBody) {
      origRawParas = Array.prototype.slice.call(origBody.querySelectorAll('.orig-line')).map(function (p) {
        return p.textContent || '';
      });
    }

    function escapeRegExp(s) {
      return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }

    function focusMatch(idx) {
      if (!currentMatches.length) return;
      matchIndex = ((idx % currentMatches.length) + currentMatches.length) % currentMatches.length;
      currentMatches.forEach(function (m, i) { m.classList.toggle('current', i === matchIndex); });
      currentMatches[matchIndex].scrollIntoView({ block: 'center', behavior: 'smooth' });
      if (origCount) origCount.textContent = (matchIndex + 1) + '/' + currentMatches.length;
    }

    function runOrigSearch(query) {
      if (!origBody) return;
      var q = (query || '').trim();
      var lines = origBody.querySelectorAll('.orig-line');
      currentMatches = [];
      matchIndex = -1;
      if (!q) {
        lines.forEach(function (p, idx) { p.textContent = origRawParas[idx] || ''; });
        if (origCount) origCount.textContent = '';
        return;
      }
      var re = new RegExp(escapeRegExp(q), 'gi');
      lines.forEach(function (p, idx) {
        var text = origRawParas[idx] || '';
        p.textContent = '';
        var last = 0;
        var m;
        re.lastIndex = 0;
        while ((m = re.exec(text)) !== null) {
          if (m.index > last) p.appendChild(document.createTextNode(text.slice(last, m.index)));
          var mark = document.createElement('mark');
          mark.className = 'hl';
          mark.textContent = m[0];
          p.appendChild(mark);
          currentMatches.push(mark);
          last = m.index + m[0].length;
          if (!m[0].length) break;
        }
        if (last < text.length) p.appendChild(document.createTextNode(text.slice(last)));
      });
      if (currentMatches.length) {
        focusMatch(0);
      } else if (origCount) {
        origCount.textContent = '0 匹配';
      }
    }

    if (origInput) {
      var debounceTimer = null;
      origInput.addEventListener('input', function () {
        window.clearTimeout(debounceTimer);
        debounceTimer = window.setTimeout(function () { runOrigSearch(origInput.value); }, 180);
      });
      origInput.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') {
          ev.preventDefault();
          if (currentMatches.length) focusMatch(matchIndex + (ev.shiftKey ? -1 : 1));
          else runOrigSearch(origInput.value);
        }
      });
    }
    if (origPrev) origPrev.addEventListener('click', function () { focusMatch(matchIndex - 1); });
    if (origNext) origNext.addEventListener('click', function () { focusMatch(matchIndex + 1); });
  }

  function initDiagnostics() {
    var toggleBtn = document.getElementById('toggle-issues-btn');
    var panel = document.getElementById('source-issues-panel');
    if (toggleBtn && panel) {
      toggleBtn.addEventListener('click', function () {
        var willShow = panel.hasAttribute('hidden');
        if (willShow) panel.removeAttribute('hidden');
        else panel.setAttribute('hidden', '');
        toggleBtn.setAttribute('aria-expanded', willShow ? 'true' : 'false');
        toggleBtn.textContent = willShow ? '收起问题清单' : '展开问题清单';
      });
    }

    function makeDiagBadge(cls, text) {
      var span = document.createElement('span');
      span.className = 'diag-badge ' + cls;
      span.textContent = text;
      return span;
    }

    function renderDiagResult(container, data) {
      container.textContent = '';
      var head = document.createElement('div');
      head.className = 'diag-head';
      var title = document.createElement('strong');
      title.textContent = '实时自查结果 · ' + (data.summary || '');
      var timeEl = document.createElement('span');
      timeEl.className = 'fine';
      timeEl.textContent = data.checked_at ? ('检查时间：' + data.checked_at.replace('T', ' ').slice(0, 19)) : '';
      head.appendChild(title);
      head.appendChild(timeEl);
      container.appendChild(head);

      var proxy = data.proxy || {};
      var pSec = document.createElement('div');
      pSec.className = 'diag-section';
      var pH = document.createElement('h4');
      pH.textContent = '1. 本地代理通道';
      pSec.appendChild(pH);
      var pRow = document.createElement('div');
      pRow.className = 'diag-item';
      var pLeft = document.createElement('div');
      pLeft.className = 'diag-item-left';
      pLeft.appendChild(makeDiagBadge(proxy.http_ok ? 'ok' : 'err', proxy.http_ok ? '正常' : '异常'));
      var pText = document.createElement('span');
      pText.textContent = proxy.message || '';
      pLeft.appendChild(pText);
      pRow.appendChild(pLeft);
      pSec.appendChild(pRow);
      container.appendChild(pSec);

      var cookies = data.cookies || [];
      if (cookies.length) {
        var cSec = document.createElement('div');
        cSec.className = 'diag-section';
        var cH = document.createElement('h4');
        cH.textContent = '2. 登录 Cookie 状态';
        cSec.appendChild(cH);
        var cList = document.createElement('div');
        cList.className = 'diag-list';
        cookies.forEach(function (c) {
          var row = document.createElement('div');
          row.className = 'diag-item';
          var left = document.createElement('div');
          left.className = 'diag-item-left';
          var bCls = c.status === 'ok' ? 'ok' : (c.status === 'stale' ? 'warn' : 'err');
          var bTxt = c.status === 'ok' ? '有效' : (c.status === 'stale' ? '偏旧' : '失效/缺失');
          left.appendChild(makeDiagBadge(bCls, bTxt));
          var txt = document.createElement('span');
          txt.textContent = (c.source || '') + '：' + (c.message || '');
          left.appendChild(txt);
          row.appendChild(left);
          cList.appendChild(row);
        });
        cSec.appendChild(cList);
        container.appendChild(cSec);
      }

      var sources = data.sources || [];
      var sSec = document.createElement('div');
      sSec.className = 'diag-section';
      var sH = document.createElement('h4');
      sH.textContent = '3. 启用订阅源实时探测';
      sSec.appendChild(sH);
      var sList = document.createElement('div');
      sList.className = 'diag-list';
      sources.forEach(function (s) {
        var row = document.createElement('div');
        row.className = 'diag-item';
        var left = document.createElement('div');
        left.className = 'diag-item-left';
        left.appendChild(makeDiagBadge(s.ok ? 'ok' : 'err', s.label || (s.ok ? '可达' : '异常')));
        var nameSpan = document.createElement('strong');
        nameSpan.textContent = s.short_name || s.name || '';
        var msgSpan = document.createElement('span');
        msgSpan.className = 'fine';
        msgSpan.textContent = s.message || '';
        left.appendChild(nameSpan);
        left.appendChild(msgSpan);
        row.appendChild(left);
        if (s.consecutive_failures > 0) {
          var stSpan = document.createElement('span');
          stSpan.className = 'fine';
          stSpan.textContent = '近期连续失败 ' + s.consecutive_failures + ' 次';
          row.appendChild(stSpan);
        }
        sList.appendChild(row);
      });
      sSec.appendChild(sList);
      container.appendChild(sSec);
      container.removeAttribute('hidden');
    }

    document.querySelectorAll('.diagnose-trigger').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var targetId = btn.getAttribute('data-target') || 'diagnose-result';
        var container = document.getElementById(targetId) || document.getElementById('diagnose-sidebar-result');
        var csrf = btn.getAttribute('data-csrf') || '';
        if (targetId === 'diagnose-result' && panel) {
          panel.removeAttribute('hidden');
          if (toggleBtn) {
            toggleBtn.setAttribute('aria-expanded', 'true');
            toggleBtn.textContent = '收起问题清单';
          }
        }
        if (!container) return;
        var origText = btn.textContent;
        btn.disabled = true;
        btn.textContent = '自查中…';
        container.removeAttribute('hidden');
        container.textContent = '正在检测本地代理、Cookie 与订阅源连通性（不消耗模型额度）…';
        fetch('/api/diagnose', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json' },
          body: 'csrf=' + encodeURIComponent(csrf),
        })
          .then(function (r) {
            if (!r.ok) throw new Error('HTTP ' + r.status);
            return r.json();
          })
          .then(function (data) {
            renderDiagResult(container, data);
          })
          .catch(function (err) {
            container.textContent = '自查失败：' + (err && err.message ? err.message : '网络或会话错误，请刷新页面重试');
          })
          .finally(function () {
            btn.disabled = false;
            btn.textContent = origText;
          });
      });
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    initScrollMemory();
    initForms();
    initShortcuts();
    initLivePolling();
    initPreviewAndReader();
    initDiagnostics();
  });
})();
