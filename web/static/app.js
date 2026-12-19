(function () {
  const I18N = window.WV_I18N || {};
  const tr = (key, fallback) => (I18N[key] !== undefined ? I18N[key] : (fallback || key));
  const LANG_PREFIX = window.WV_LANG_PREFIX || '';
  const prefixPath = (path) => (LANG_PREFIX ? LANG_PREFIX + path : path);
  const stripLangPrefix = (pathname) =>
    pathname.replace(/^\/(?:zh-CN|zh|en|ru)(?=\/|$)/, '') || '/';

  // Mobile nav hamburger toggle.
  const toggle = document.querySelector('.nav-toggle');
  const nav = document.getElementById('site-nav');
  if (toggle && nav) {
    const setOpen = (open) => {
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      toggle.setAttribute('aria-label', tr(open ? 'nav_close' : 'nav_open'));
    };
    toggle.addEventListener('click', (e) => {
      e.stopPropagation();
      setOpen(toggle.getAttribute('aria-expanded') !== 'true');
    });
    document.addEventListener('click', (e) => {
      if (toggle.getAttribute('aria-expanded') !== 'true') return;
      if (nav.contains(e.target) || toggle.contains(e.target)) return;
      setOpen(false);
    });
    nav.addEventListener('click', (e) => {
      if (e.target.tagName === 'A') setOpen(false);
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') setOpen(false);
    });
  }
})();


// Custom model-name combobox: type-to-filter + tap-to-select.
(function () {
  const input = document.getElementById('model');
  const list = document.getElementById('model-list');
  if (!input || !list) return;
  let items = Array.from(list.querySelectorAll('.combo-item'));

  function filter(q) {
    const ql = (q || '').toLowerCase().trim();
    items.forEach((it) => {
      const v = (it.getAttribute('data-value') || '').toLowerCase();
      const match = ql === '' || v.includes(ql);
      it.classList.toggle('no-match', !match);
      it.hidden = false;
    });
    list.hidden = items.length === 0;
  }

  function bindItem(it) {
    it.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      input.value = it.getAttribute('data-value');
      list.hidden = true;
      input.blur();
    });
  }
  items.forEach(bindItem);

  window.wizSetModelChoices = function (values) {
    list.innerHTML = '';
    values.forEach((v) => {
      const li = document.createElement('li');
      li.className = 'combo-item';
      li.setAttribute('data-value', v);
      li.textContent = v;
      list.appendChild(li);
    });
    items = Array.from(list.querySelectorAll('.combo-item'));
    items.forEach(bindItem);
  };

  input.addEventListener('focus', () => filter(input.value));
  input.addEventListener('input', () => filter(input.value));
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') list.hidden = true;
  });
  document.addEventListener('pointerdown', (e) => {
    if (e.target === input || list.contains(e.target)) return;
    list.hidden = true;
  });
})();


// Pre-submission probe: call /api/probe on api_key blur, render an inline pill
// and offer cross-protocol handoff when the key has no models for this page.
(function () {
  const I18N = window.WV_I18N || {};
  const tr = (key, fallback) => (I18N[key] !== undefined ? I18N[key] : (fallback || key));
  const LANG_PREFIX = window.WV_LANG_PREFIX || '';
  const BASE_PATH = window.WV_BASE_PATH || '';
  const stripBasePath = (pathname) =>
    BASE_PATH && (pathname === BASE_PATH || pathname.startsWith(BASE_PATH + '/'))
      ? (pathname.slice(BASE_PATH.length) || '/')
      : (pathname || '/');
  const withBase = (path) => (BASE_PATH && path.startsWith('/') ? BASE_PATH + path : path);
  const pathname = stripBasePath(location.pathname).replace(/^\/(?:zh-CN|zh|en|ru)(?=\/|$)/, '') || '/';
  const protocol =
    pathname.startsWith('/claude') ? 'anthropic' :
    pathname.startsWith('/openai') ? 'openai' :
    pathname.startsWith('/gemini') ? 'gemini' : null;
  if (!protocol) return;

  const protoLabel = {anthropic: 'Claude', openai: 'OpenAI', gemini: 'Gemini'}[protocol];
  const protoPath = {
    anthropic: withBase(LANG_PREFIX + '/claude'),
    openai: withBase(LANG_PREFIX + '/openai'),
    gemini: withBase(LANG_PREFIX + '/gemini'),
  };

  const baseUrlInput = document.getElementById('base_url');
  const apiKeyInput = document.getElementById('api_key');
  const modelInput = document.getElementById('model');
  if (!baseUrlInput || !apiKeyInput) return;

  const apiKeyField = apiKeyInput.closest('.field');
  const pill = document.createElement('div');
  pill.id = 'probe-pill';
  pill.className = 'probe-pill';
  pill.hidden = true;
  apiKeyField.appendChild(pill);

  let inflight = null;
  let lastKey = null;

  async function runProbe() {
    const baseUrl = baseUrlInput.value.trim();
    const apiKey = apiKeyInput.value.trim();
    if (!baseUrl || !apiKey || apiKey.length < 8) return;
    if (!/^https?:\/\//.test(baseUrl)) return;

    const key = baseUrl + '|' + apiKey.length + ':' + apiKey.slice(-4);
    if (key === lastKey) return;
    lastKey = key;

    setPill('neutral', tr('probe_checking'));
    if (inflight) inflight.abort && inflight.abort();
    const ctrl = new AbortController();
    inflight = ctrl;

    const fd = new FormData();
    fd.set('base_url', baseUrl);
    fd.set('api_key', apiKey);
    let r, data;
    try {
      r = await fetch(withBase('/api/probe'), {method: 'POST', body: fd, signal: ctrl.signal});
      data = await r.json();
    } catch (e) {
      if (e.name === 'AbortError') return;
      setPill('warn', tr('probe_failed_note'));
      return;
    }
    if (r.status === 429) {
      setPill('warn', '⚠ ' + (data.error || tr('probe_rate_limited')) + ' (' + tr('probe_still_submit') + ')');
      lastKey = null;
      return;
    }
    renderProbeResult(data);
  }

  function renderProbeResult(data) {
    if (!data.ok) {
      if (data.auth_ok === false) {
        setPill('fail', '🔴 ' + (data.error || tr('probe_auth_failed')));
      } else {
        setPill('warn', '⚪ ' + (data.error || tr('probe_failed')) + ' — ' + tr('probe_no_effect'));
      }
      return;
    }

    if (!data.models_endpoint_supported) {
      setPill('neutral', '⚪ ' + (data.note || tr('probe_no_endpoint')) + ' (' + tr('probe_can_continue') + ')');
      return;
    }

    const myModels = (data.by_protocol && data.by_protocol[protocol]) || [];
    const total = data.raw_count || 0;

    if (myModels.length === 0) {
      const others = Object.keys(data.by_protocol || {})
        .filter((p) => p !== protocol && data.by_protocol[p].length > 0)
        .map((p) => ({proto: p, count: data.by_protocol[p].length, sample: data.by_protocol[p][0]}));

      let html =
        '<div class="probe-headline">' + escapeHtml(tr('probe_none_headline').replace('{proto}', protoLabel)) + '</div>' +
        '<div class="probe-detail">' + escapeHtml(tr('probe_none_detail').replace('{total}', String(total))) + '</div>';
      if (others.length) {
        html += '<div class="probe-actions">';
        others.forEach((o) => {
          const label = {anthropic: 'Claude', openai: 'OpenAI', gemini: 'Gemini'}[o.proto];
          const text = tr('probe_handoff')
            .replace('{proto}', label)
            .replace('{count}', String(o.count));
          html +=
            '<button type="button" class="btn btn-ghost probe-action" data-handoff="' + o.proto + '">' +
            escapeHtml(text) + '</button>';
        });
        html += '</div>';
      }
      setPillHtml('warn', html);
      bindHandoff();
      setSubmitEnabled(false, tr('probe_no_protocol_models').replace('{proto}', protoLabel));
      return;
    }

    const sample = myModels.slice(0, 4).join(', ');
    const more = myModels.length > 4
      ? tr('probe_some_more').replace('{count}', String(myModels.length))
      : '';
    setPillHtml(
      'ok',
      '<div class="probe-headline">' + escapeHtml(tr('probe_some_headline')
        .replace('{total}', String(total))
        .replace('{count}', String(myModels.length))) + '</div>' +
      '<div class="probe-detail">' + escapeHtml(sample) + escapeHtml(more) + '</div>'
    );

    if (window.wizSetModelChoices) {
      window.wizSetModelChoices(myModels);
    }
    setSubmitEnabled(true);
    window.wizBestByProtocol = data.best_by_protocol || {};

    const best = (data.best_by_protocol && data.best_by_protocol[protocol]) || myModels[0];
    if (modelInput && modelInput.value.trim() && !myModels.includes(modelInput.value.trim())) {
      modelInput.value = best;
    }
  }

  function setPill(level, text) {
    pill.className = 'probe-pill probe-' + level;
    pill.textContent = text;
    pill.hidden = false;
  }
  function setPillHtml(level, html) {
    pill.className = 'probe-pill probe-' + level;
    pill.innerHTML = html;
    pill.hidden = false;
  }

  function setSubmitEnabled(ok, reason) {
    const btn = document.getElementById('submit-btn');
    if (!btn) return;
    btn.disabled = !ok;
    btn.title = ok ? '' : (reason || '');
  }

  function bindHandoff() {
    pill.querySelectorAll('[data-handoff]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const target = btn.getAttribute('data-handoff');
        try {
          sessionStorage.setItem('wizverify:handoff', JSON.stringify({
            base_url: baseUrlInput.value.trim(),
            api_key: apiKeyInput.value.trim(),
            from: protocol,
          }));
        } catch (_) { /* sessionStorage unavailable */ }
        location.href = protoPath[target];
      });
    });
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  apiKeyInput.addEventListener('blur', runProbe);
  baseUrlInput.addEventListener('blur', () => {
    lastKey = null;
    runProbe();
  });

  try {
    const raw = sessionStorage.getItem('wizverify:handoff');
    if (raw) {
      sessionStorage.removeItem('wizverify:handoff');
      const data = JSON.parse(raw);
      if (data && data.base_url && data.api_key) {
        baseUrlInput.value = data.base_url;
        apiKeyInput.value = data.api_key;
        const fromLabel = {anthropic: 'Claude', openai: 'OpenAI', gemini: 'Gemini'}[data.from] || data.from;
        setPill('neutral', tr('probe_handoff_loaded').replace('{from}', fromLabel));
        setTimeout(runProbe, 50);
      }
    }
  } catch (_) { /* malformed handoff */ }
})();


(function () {
  const I18N = window.WV_I18N || {};
  const tr = (key, fallback) => (I18N[key] !== undefined ? I18N[key] : (fallback || key));
  const form = document.getElementById('detect-form');
  if (!form) return;
  const submitBtn = document.getElementById('submit-btn');
  const errBox = document.getElementById('form-error');
  const BASE_PATH = window.WV_BASE_PATH || '';
  const stripBasePath = (pathname) =>
    BASE_PATH && (pathname === BASE_PATH || pathname.startsWith(BASE_PATH + '/'))
      ? (pathname.slice(BASE_PATH.length) || '/')
      : (pathname || '/');
  const appPathname = () =>
    stripBasePath(location.pathname).replace(/^\/(?:zh-CN|zh|en|ru)(?=\/|$)/, '') || '/';

  function endpointFor() {
    const explicit = form.getAttribute('data-endpoint');
    if (explicit) return explicit;
    const path = appPathname();
    const endpoint = path.startsWith('/claude')
      ? '/api/detect/claude'
      : path.startsWith('/openai')
      ? '/api/detect/openai'
      : path.startsWith('/gemini')
      ? '/api/detect/gemini'
      : '/api/detect';
    return BASE_PATH ? BASE_PATH + endpoint : endpoint;
  }

  function currentProtocol() {
    const p = appPathname();
    return p.startsWith('/claude') ? 'anthropic' :
           p.startsWith('/openai') ? 'openai' :
           p.startsWith('/gemini') ? 'gemini' : null;
  }

  function renderModelDeadError(detail) {
    const proto = currentProtocol();
    const recommended = (window.wizBestByProtocol || {})[proto];
    const dead = detail.model || tr('model_dead_default');
    const reason = detail.upstream_error || tr('model_dead_reason');

    errBox.innerHTML = '';
    errBox.hidden = false;
    errBox.classList.add('form-error-rich');

    const title = document.createElement('div');
    title.className = 'form-error-title';
    title.textContent = tr('model_dead_title');
    errBox.appendChild(title);

    const body = document.createElement('div');
    body.className = 'form-error-body';
    body.textContent = `${dead}: ${reason}`;
    errBox.appendChild(body);

    const actions = document.createElement('div');
    actions.className = 'form-error-actions';

    if (recommended && recommended !== dead) {
      const swapBtn = document.createElement('button');
      swapBtn.type = 'button';
      swapBtn.className = 'btn btn-primary';
      swapBtn.textContent = tr('swap_retry').replace('{model}', recommended);
      swapBtn.addEventListener('click', () => {
        const modelInput = document.getElementById('model');
        if (modelInput) modelInput.value = recommended;
        errBox.hidden = true;
        errBox.classList.remove('form-error-rich');
        const force = form.querySelector('input[name="force"]');
        if (force) force.value = '';
        form.requestSubmit();
      });
      actions.appendChild(swapBtn);
    }

    const forceBtn = document.createElement('button');
    forceBtn.type = 'button';
    forceBtn.className = 'btn btn-ghost';
    forceBtn.textContent = tr('force_submit');
    forceBtn.title = tr('force_submit_title');
    forceBtn.addEventListener('click', () => {
      let force = form.querySelector('input[name="force"]');
      if (!force) {
        force = document.createElement('input');
        force.type = 'hidden';
        force.name = 'force';
        form.appendChild(force);
      }
      force.value = '1';
      errBox.hidden = true;
      errBox.classList.remove('form-error-rich');
      form.requestSubmit();
    });
    actions.appendChild(forceBtn);
    errBox.appendChild(actions);
  }

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    errBox.hidden = true;
    errBox.classList.remove('form-error-rich');
    submitBtn.disabled = true;
    submitBtn.textContent = tr('submit_checking');

    const fd = new FormData(form);
    try {
      const r = await fetch(endpointFor(), {method: 'POST', body: fd});
      if (r.status === 422) {
        const j = await r.json().catch(() => ({}));
        const detail = j && j.detail;
        if (detail && detail.code === 'model_not_alive') {
          renderModelDeadError(detail);
          submitBtn.disabled = false;
          submitBtn.textContent = tr('submit_start');
          return;
        }
      }
      if (!r.ok) {
        const j = await r.json().catch(() => ({detail: tr('request_failed')}));
        const msg = typeof j.detail === 'string' ? j.detail
          : (j.detail && j.detail.message) || ('HTTP ' + r.status);
        throw new Error(msg);
      }
      const j = await r.json();
      form.api_key.value = '';
      const force = form.querySelector('input[name="force"]');
      if (force) force.value = '';
      location.href = (BASE_PATH || '') + '/r/' + encodeURIComponent(j.job_id);
    } catch (e) {
      errBox.hidden = false;
      errBox.textContent = e.message || tr('submit_failed');
      submitBtn.disabled = false;
      submitBtn.textContent = tr('submit_start');
    }
  });
})();


// FAQ dual-mode toggle (layperson / developer).
(() => {
  const STORAGE_KEY = 'wizverify_faq_mode';
  const sections = document.querySelectorAll('.faq[data-mode]');
  if (!sections.length) return;

  const saved = (() => {
    try { return localStorage.getItem(STORAGE_KEY); } catch { return null; }
  })();
  if (saved === 'layperson' || saved === 'developer') {
    sections.forEach((sec) => {
      sec.dataset.mode = saved;
      sec.querySelectorAll('.faq-mode-btn').forEach((b) => {
        const active = b.dataset.mode === saved;
        b.classList.toggle('faq-mode-active', active);
        b.setAttribute('aria-selected', active ? 'true' : 'false');
      });
    });
  }

  sections.forEach((sec) => {
    sec.querySelectorAll('.faq-mode-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.dataset.mode;
        if (!mode) return;
        sec.dataset.mode = mode;
        sec.querySelectorAll('.faq-mode-btn').forEach((b) => {
          const active = b === btn;
          b.classList.toggle('faq-mode-active', active);
          b.setAttribute('aria-selected', active ? 'true' : 'false');
        });
        try { localStorage.setItem(STORAGE_KEY, mode); } catch { /* ignore */ }
      });
    });
  });
})();
