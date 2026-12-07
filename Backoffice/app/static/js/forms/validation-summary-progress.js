(() => {
  function $(id) {
    return document.getElementById(id);
  }

  // AI validation sources (persisted in browser; also mirrored to URL as ai_sources=...)
  const AI_VALIDATION_SOURCES_STORAGE_KEY = 'ifrc_ai_validation_sources_v2';
  const AI_VALIDATION_SOURCES_ALLOWED = ['historical', 'system_documents', 'upr_documents'];
  const AI_VALIDATION_SOURCES_DEFAULT = ['historical', 'system_documents', 'upr_documents'];

  function uniq(arr) {
    const out = [];
    const seen = new Set();
    for (const v of (arr || [])) {
      const s = String(v || '').trim();
      if (!s || seen.has(s)) continue;
      seen.add(s);
      out.push(s);
    }
    return out;
  }

  function loadAiValidationSources() {
    try {
      const raw = localStorage.getItem(AI_VALIDATION_SOURCES_STORAGE_KEY);
      if (!raw) return AI_VALIDATION_SOURCES_DEFAULT.slice();
      const parsed = JSON.parse(raw);
      const arr = Array.isArray(parsed) ? parsed : [];
      const norm = uniq(arr).filter((v) => AI_VALIDATION_SOURCES_ALLOWED.includes(v));
      return norm.length ? norm : AI_VALIDATION_SOURCES_DEFAULT.slice();
    } catch {
      return AI_VALIDATION_SOURCES_DEFAULT.slice();
    }
  }

  function saveAiValidationSources(arr) {
    try {
      const norm = uniq(arr).filter((v) => AI_VALIDATION_SOURCES_ALLOWED.includes(v));
      localStorage.setItem(AI_VALIDATION_SOURCES_STORAGE_KEY, JSON.stringify(norm));
    } catch {
      // ignore
    }
  }

  function sourcesFromUiOrStorage() {
    const cbHist = $('ai-src-historical');
    const cbSys = $('ai-src-system');
    const cbUpr = $('ai-src-upr');
    if (!(cbHist && cbSys && cbUpr)) return loadAiValidationSources();
    const sel = [];
    if (cbHist.checked) sel.push('historical');
    if (cbSys.checked) sel.push('system_documents');
    if (cbUpr.checked) sel.push('upr_documents');
    return sel.length ? sel : AI_VALIDATION_SOURCES_DEFAULT.slice();
  }

  function normalizeSourcesFromUrlParam(raw) {
    if (!raw) return null;
    const parts = String(raw)
      .split(',')
      .map((s) => String(s || '').trim())
      .filter(Boolean);
    const norm = uniq(parts).filter((v) => AI_VALIDATION_SOURCES_ALLOWED.includes(v));
    return norm.length ? norm : null;
  }

  function arraysEqual(a, b) {
    const aa = Array.isArray(a) ? a : [];
    const bb = Array.isArray(b) ? b : [];
    if (aa.length !== bb.length) return false;
    for (let i = 0; i < aa.length; i += 1) {
      if (aa[i] !== bb[i]) return false;
    }
    return true;
  }

  function getAppEl() {
    return document.getElementById('validation-summary-app');
  }

  function safeJsonParse(s) {
    try { return JSON.parse(s || '{}'); } catch { return {}; }
  }

  function init() {
    const app = getAppEl();
    if (!app) return;

    // Ensure URL carries ai_sources from localStorage so server-side generated SSE/PDF URLs use it.
    // Do a one-time replace reload if missing/mismatched (guarded by _ai_src_sync=1).
    try {
      const desired = loadAiValidationSources();
      const u = new URL(window.location.href);
      const cur = normalizeSourcesFromUrlParam(u.searchParams.get('ai_sources'));
      const alreadySynced = u.searchParams.get('_ai_src_sync') === '1';
      if (!alreadySynced && (!cur || !arraysEqual(cur, desired))) {
        u.searchParams.set('ai_sources', desired.join(','));
        u.searchParams.set('_ai_src_sync', '1');
        window.location.replace(u.toString());
        return;
      }
    } catch {
      // ignore
    }

    const cfg = {
      sseUrl: app.dataset.sseUrl || '',
      pdfUrl: app.dataset.pdfUrl || '',
      cancelUrl: app.dataset.cancelUrl || '',
      overviewUrl: app.dataset.overviewUrl || '',
      runId: app.dataset.runId || '',
      csrfToken: app.dataset.csrfToken || '',
      labels: {
        notRun: app.dataset.labelNotRun || 'not run',
        failed: app.dataset.labelFailed || 'failed',
        good: app.dataset.labelGood || 'good',
        discrepancy: app.dataset.labelDiscrepancy || 'discrepancy',
        uncertain: app.dataset.labelUncertain || 'uncertain',
        running: app.dataset.labelRunning || 'running',
        done: app.dataset.labelDone || 'Done',
        cancelling: app.dataset.labelCancelling || 'Cancelling…',
        cancelled: app.dataset.labelCancelled || 'Cancelled',
        cancelFailed: app.dataset.labelCancelFailed || 'Cancel failed',
        connectionLost: app.dataset.labelConnectionLost || 'Connection lost.',
        runRemaining: app.dataset.labelRunRemaining || 'Run remaining',
        rerunAll: app.dataset.labelRerunAll || 'Re-run all',
        rerunConfirm: app.dataset.labelRerunConfirm || 'All items already have AI opinions. Re-run all validations and overwrite them?',
      },
    };

    function capitalizeFirst(s) {
      const t = String(s ?? '').trim();
      if (!t) return '';
      // Locale-aware uppercasing of the first character only
      return t.charAt(0).toLocaleUpperCase() + t.slice(1);
    }

    const els = {
      good: $('count-good'),
      discrepancy: $('count-discrepancy'),
      uncertain: $('count-uncertain'),
      failed: $('count-failed'),
      missing: $('count-missing'),
      completed: $('completed-count'),
      toRun: $('to-run-count'),
      statusDot: $('status-dot'),
      statusText: $('status-text'),
      openPdf: $('open-pdf-btn'),
      cancelBtn: $('cancel-btn'),
      closeBtn: $('close-btn'),
      includeNonReported: $('include-non-reported'),
      runMissingBtn: $('run-missing-btn'),
    };

    // Initialize sources UI (if present on this page)
    (function initAiSourcesUi() {
      const cbHist = $('ai-src-historical');
      const cbSys = $('ai-src-system');
      const cbUpr = $('ai-src-upr');
      if (!(cbHist && cbSys && cbUpr)) return;

      const selected = loadAiValidationSources();
      cbHist.checked = selected.includes('historical');
      cbSys.checked = selected.includes('system_documents');
      cbUpr.checked = selected.includes('upr_documents');

      function persistAndReflectUrl() {
        // Enforce at least one selection (fallback to defaults)
        if (!cbHist.checked && !cbSys.checked && !cbUpr.checked) {
          cbHist.checked = true;
          cbSys.checked = true;
          cbUpr.checked = true;
        }
        const sel = sourcesFromUiOrStorage();
        saveAiValidationSources(sel);
        // Update current URL param for shareability; do not reload or re-run.
        try {
          const u = new URL(window.location.href);
          u.searchParams.set('ai_sources', sel.join(','));
          window.history.replaceState(null, '', u.toString());
        } catch {
          // ignore
        }
      }
      cbHist.addEventListener('change', persistAndReflectUrl);
      cbSys.addEventListener('change', persistAndReflectUrl);
      cbUpr.addEventListener('change', persistAndReflectUrl);

      // Close <details> when clicking outside
      const details = document.getElementById('ai-validation-sources-details');
      if (details && details.tagName && details.tagName.toLowerCase() === 'details') {
        document.addEventListener('click', (ev) => {
          const t = ev && ev.target ? ev.target : null;
          if (!t) return;
          if (details.contains(t)) return;
          details.open = false;
        });
      }
    })();

    function escapeHtml(input) {
      const s = String(input ?? '');
      return s
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
    }

    function normalizeText(v) {
      if (v === null || v === undefined) return '';
      const s = String(v).trim();
      if (!s) return '';
      const lo = s.toLowerCase();
      if (lo === 'none' || lo === 'null' || lo === 'undefined') return '';
      return s;
    }

    function formatSourcesHtml(srcs) {
      if (!Array.isArray(srcs) || srcs.length === 0) return '';
      const items = srcs.slice(0, 5).map((s) => {
        if (!s || typeof s !== 'object') return '';
        const title = normalizeText(s.document_title) || (s.document_id ? `Document ${String(s.document_id)}` : 'Document');
        const url = window.SafeDom ? window.SafeDom.safeUrl(normalizeText(s.document_url), { allowSameOrigin: false }) : '';
        const page = (s.page_number !== null && s.page_number !== undefined && Number.isFinite(Number(s.page_number))) ? Number(s.page_number) : null;
        const quote = normalizeText(s.quote);
        const pageTxt = (page !== null && page > 0) ? ` (p. ${page})` : '';
        const quoteTxt = quote ? ` — “${quote}”` : '';
        const titleHtml = url
          ? `<a class="src-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(title)}</a>`
          : `<span class="src-link">${escapeHtml(title)}</span>`;
        return `<li>${titleHtml}${escapeHtml(pageTxt)}${quoteTxt ? `<span>${escapeHtml(quoteTxt)}</span>` : ''}</li>`;
      }).filter(Boolean).join('');
      if (!items) return '';
      return `<div class="src-block"><div class="src-title">Sources</div><ul class="src-list">${items}</ul></div>`;
    }

    function formatOpinionHtml(validation) {
      const summary = normalizeText(validation?.opinion_summary || validation?.opinion_text);
      const details = normalizeText(validation?.opinion_details);
      const decision = normalizeText(validation?.decision);
      const basis = Array.isArray(validation?.opinion_basis) ? validation.opinion_basis.filter(Boolean) : [];
      const sources = Array.isArray(validation?.opinion_sources) ? validation.opinion_sources : [];

      if (!summary && !details && !decision && basis.length === 0 && sources.length === 0) return '-';

      const hasExpandable = !!(details || decision || basis.length || sources.length);

      if (!hasExpandable) return escapeHtml(summary || '-');

      const popupPayload = encodeURIComponent(JSON.stringify({ summary, details, decision, basis, sources }));

      return `
        <div class="op-wrap">
          ${summary ? `<div class="op-summary">${escapeHtml(summary)}</div>` : ''}
          <button class="op-more-btn ai-popup-trigger" data-ai-popup="${escapeHtml(popupPayload)}" type="button">
            <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" style="flex-shrink:0" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4m0 4h.01"/></svg>
            More details
          </button>
        </div>
      `.trim();
    }

    function existingOpinionCount() {
      return ['good', 'discrepancy', 'uncertain', 'failed']
        .reduce((sum, key) => sum + Number(els[key] && els[key].textContent ? els[key].textContent : 0), 0);
    }

    function missingCount() {
      return Number(els.missing && els.missing.textContent ? els.missing.textContent : 0);
    }

    function refreshRunButton() {
      if (!els.runMissingBtn) return;
      const missing = missingCount();
      const existing = existingOpinionCount();
      if (missing === 0 && existing > 0) {
        els.runMissingBtn.textContent = cfg.labels.rerunAll;
      } else {
        els.runMissingBtn.textContent = cfg.labels.runRemaining;
      }
    }

    function startRun(runMode) {
      try {
        const u = new URL(window.location.href);
        u.searchParams.set('run', '1');
        u.searchParams.set('run_mode', runMode);
        u.searchParams.set('ai_sources', sourcesFromUiOrStorage().join(','));
        u.searchParams.delete('run_id');
        window.location.assign(u.toString());
      } catch {
        window.location.reload();
      }
    }

    function setCounts(counts) {
      if (!counts) return;
      if (els.good) els.good.textContent = String(counts.good ?? 0);
      if (els.discrepancy) els.discrepancy.textContent = String(counts.discrepancy ?? 0);
      if (els.uncertain) els.uncertain.textContent = String(counts.uncertain ?? 0);
      if (els.failed) els.failed.textContent = String(counts.failed ?? 0);
      if (els.missing) els.missing.textContent = String(counts.missing ?? 0);
      refreshRunButton();
    }

    function validationForRow(row, validation) {
      const key = row && row.getAttribute ? (row.getAttribute('data-line-key') || '') : '';
      if (!key) return validation || {};
      const lines = Array.isArray(validation?.line_verdicts) ? validation.line_verdicts : [];
      const line = lines.find((entry) => entry && String(entry.key) === key);
      if (!line) return validation || {};
      return {
        ...(validation || {}),
        verdict: line.verdict || validation?.verdict,
        confidence: line.confidence != null ? line.confidence : validation?.confidence,
        opinion_summary: line.opinion || validation?.opinion_summary,
        opinion_text: line.opinion || validation?.opinion_text,
        opinion_details: validation?.opinion_details || validation?.opinion_summary || '',
      };
    }

    function rowsForValidationTarget(fid) {
      if (fid === null || fid === undefined || fid === '') return [];
      const target = String(fid).replace(/"/g, '');
      return Array.from(document.querySelectorAll('[data-validation-target="' + target + '"]'));
    }

    function renderBadge(fid, validation) {
      const badge = $(`badge-${fid}`);
      if (!badge) return;
      const status = String(validation?.status || '').toLowerCase();
      const verdict = String(validation?.verdict || '').toLowerCase();

      badge.className = 'badge';
      if (!verdict) {
        badge.classList.add('miss');
        badge.textContent = capitalizeFirst(cfg.labels.notRun);
        return;
      }
      if (status === 'failed') {
        badge.classList.add('fail');
        badge.textContent = capitalizeFirst(cfg.labels.failed);
        return;
      }
      if (verdict === 'good') { badge.classList.add('good'); badge.textContent = capitalizeFirst(cfg.labels.good); return; }
      if (verdict === 'discrepancy') { badge.classList.add('disc'); badge.textContent = capitalizeFirst(cfg.labels.discrepancy); return; }
      badge.classList.add('unc');
      badge.textContent = capitalizeFirst(cfg.labels.uncertain);
    }

    function paintRow(rowId, validation) {
      renderBadge(rowId, validation);
      const confEl = $(`conf-${rowId}`);
      if (confEl) {
        const c = validation?.confidence;
        const n = (c !== null && c !== undefined) ? Number(c) : NaN;
        confEl.textContent = Number.isFinite(n) ? `${Math.round(n * 100)}%` : '-';
      }
      const opEl = $(`op-${rowId}`);
      if (opEl) {
        const opinionHtml = formatOpinionHtml(validation);
        if (window.SafeDom && window.SafeDom.setHtml) {
          window.SafeDom.setHtml(opEl, opinionHtml);
        } else {
          opEl.textContent = opinionHtml;
        }
      }
    }

    function renderRowUpdate(fid, validation) {
      const rows = rowsForValidationTarget(fid);
      if (!rows.length) {
        paintRow(fid, validation);
        return;
      }
      rows.forEach((row) => {
        const rowId = row.getAttribute('data-form-data-id') || fid;
        paintRow(rowId, validationForRow(row, validation));
      });
    }

    function markRunning(fid) {
      const rows = rowsForValidationTarget(fid);
      const badges = rows.length
        ? rows.map((row) => $(`badge-${row.getAttribute('data-form-data-id')}`)).filter(Boolean)
        : [$(`badge-${fid}`)].filter(Boolean);
      badges.forEach((badge) => {
        badge.className = 'badge run';
        badge.textContent = capitalizeFirst(cfg.labels.running);
      });
    }

    let es = null;

    if (els.openPdf) {
      els.openPdf.addEventListener('click', () => {
        if (cfg.pdfUrl) window.open(cfg.pdfUrl, '_blank', 'noopener,noreferrer');
      });
    }
    if (els.includeNonReported) {
      els.includeNonReported.addEventListener('change', () => {
        try {
          const u = new URL(window.location.href);
          const checked = !!els.includeNonReported.checked;
          u.searchParams.set('include_non_reported', checked ? '1' : '0');
          u.searchParams.set('ai_sources', sourcesFromUiOrStorage().join(','));
          // Show/hide rows only; do NOT auto-run when toggling.
          u.searchParams.set('run', '0');
          u.searchParams.set('run_mode', 'missing');
          u.searchParams.delete('run_id');
          window.location.assign(u.toString());
        } catch (e) {
          // fallback: hard reload
          window.location.reload();
        }
      });
    }
    if (els.runMissingBtn) {
      els.runMissingBtn.addEventListener('click', () => {
        const missing = missingCount();
        const existing = existingOpinionCount();
        if (missing === 0 && existing > 0) {
          if (typeof window.showConfirmation === 'function') {
            window.showConfirmation(cfg.labels.rerunConfirm, () => { startRun('all'); });
          }
          return;
        }
        startRun('missing');
      });
      refreshRunButton();
    }
    if (els.closeBtn) {
      els.closeBtn.addEventListener('click', () => window.close());
    }
    if (els.cancelBtn) {
      els.cancelBtn.addEventListener('click', async () => {
        try {
          els.cancelBtn.disabled = true;
          if (els.statusText) els.statusText.textContent = cfg.labels.cancelling;
          if (es) es.close();
          const fn = (window.getFetch && window.getFetch()) || fetch;
          await fn(cfg.cancelUrl, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRFToken': cfg.csrfToken,
              'X-Requested-With': 'XMLHttpRequest',
            },
            credentials: 'same-origin',
            body: JSON.stringify({ run_id: cfg.runId }),
          });
          if (els.statusDot) els.statusDot.classList.remove('running');
          if (els.statusText) els.statusText.textContent = cfg.labels.cancelled;
          if (els.openPdf) els.openPdf.disabled = false;
        } catch (e) {
          if (els.statusText) els.statusText.textContent = cfg.labels.cancelFailed;
        }
      });
    }

    // Start SSE
    if (!cfg.sseUrl) return;
    es = new EventSource(cfg.sseUrl, { withCredentials: true });

    es.addEventListener('init', (ev) => {
      const data = safeJsonParse(ev.data);
      setCounts(data.counts);
      const total = data.total_items != null ? data.total_items : (data.to_run || []).length;
      if (els.toRun) els.toRun.textContent = String(total);
      if (els.completed) els.completed.textContent = String(data.completed ?? 0);
      refreshRunButton();
    });

    es.addEventListener('snapshot', (ev) => {
      const data = safeJsonParse(ev.data);
      const items = data.items || [];
      for (const it of items) {
        if (!it || !it.form_data_id) continue;
        if (it.validation) renderRowUpdate(it.form_data_id, it.validation);
      }
    });

    es.addEventListener('started', (ev) => {
      const data = safeJsonParse(ev.data);
      if (data.form_data_id) markRunning(data.form_data_id);
    });

    es.addEventListener('item', (ev) => {
      const data = safeJsonParse(ev.data);
      const fid = data.form_data_id;
      if (fid) renderRowUpdate(fid, data.validation || {});
      setCounts(data.counts);
      if (data.completed != null && els.completed) els.completed.textContent = String(data.completed);
      if (data.total_items != null && els.toRun) els.toRun.textContent = String(data.total_items);
    });

    es.addEventListener('done', (ev) => {
      const data = safeJsonParse(ev.data);
      setCounts(data.counts);
      if (data.total_items != null && els.toRun) els.toRun.textContent = String(data.total_items);
      if (data.completed != null && els.completed) els.completed.textContent = String(data.completed);
      if (els.statusDot) {
        els.statusDot.classList.remove('running');
        els.statusDot.classList.add('done');
      }
      if (els.statusText) els.statusText.textContent = cfg.labels.done;
      if (els.openPdf) els.openPdf.disabled = false;
      if (els.cancelBtn) els.cancelBtn.disabled = true;
      es.close();
    });

    es.addEventListener('cancelled', (ev) => {
      const data = safeJsonParse(ev.data);
      setCounts(data.counts);
      if (data.total_items != null && els.toRun) els.toRun.textContent = String(data.total_items);
      if (data.completed != null && els.completed) els.completed.textContent = String(data.completed);
      if (els.statusDot) els.statusDot.classList.remove('running');
      if (els.statusText) els.statusText.textContent = cfg.labels.cancelled;
      if (els.openPdf) els.openPdf.disabled = false;
      if (els.cancelBtn) els.cancelBtn.disabled = true;
      es.close();
    });

    es.addEventListener('error', () => {
      if (els.statusDot) els.statusDot.classList.remove('running');
      if (els.statusText) els.statusText.textContent = cfg.labels.connectionLost;
    });

    if (cfg.overviewUrl) {
      fetch(cfg.overviewUrl, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then((res) => res.json())
        .then((data) => {
          const panel = document.getElementById('assignment-review-panel');
          if (!panel || !data || data.success === false) return;
          const headline = document.getElementById('assignment-review-headline');
          if (headline) headline.textContent = data.headline || '';
          const figuresEl = document.getElementById('assignment-review-figures');
          if (figuresEl) {
            figuresEl.innerHTML = (data.overview_figures || []).map((row) => (
              `<div class="fig"><div class="k">${escapeHtml(row.label || '')}</div><div class="v">${escapeHtml(row.value || '')}</div></div>`
            )).join('');
          }
          const narrative = document.getElementById('assignment-review-narrative');
          if (narrative) {
            const narrativeText = String(data.narrative || '').trim();
            // Deliberately empty (heuristic fallback, or an LLM with nothing to add
            // beyond the figures/needs-attention/good-shape lists below) — hide the
            // box instead of leaving a blank gap.
            if (narrativeText && narrativeText !== String(data.headline || '').trim()) {
              narrative.textContent = narrativeText;
              narrative.hidden = false;
            } else {
              narrative.textContent = '';
              narrative.hidden = true;
            }
          }

          // Numbered "Needs attention" list — clickable when it maps to a form item,
          // scrolls/flashes the matching table row below.
          const bad = document.getElementById('assignment-review-not');
          const badLabel = document.getElementById('assignment-review-not-label');
          if (bad) {
            const items = data.whats_not || data.issues || [];
            bad.innerHTML = items.map((row, idx) => {
              const text = typeof row === 'string' ? row : (row.text || row.opinion_summary || '');
              const label = typeof row === 'string' ? '' : (row.label || '');
              const itemId = typeof row === 'string' ? '' : (row.form_item_id ? String(row.form_item_id) : '');
              const sevRaw = typeof row === 'string'
                ? 'flag'
                : (row.severity || (row.verdict === 'discrepancy' ? 'flag' : 'highlight'));
              const sev = sevRaw === 'flag' ? 'flag' : 'highlight';
              const bodyHtml = escapeHtml(label ? `${label}: ${text}` : text);
              const inner = itemId
                ? `<button type="button" class="issue-text-btn" data-item-id="${escapeHtml(itemId)}">${bodyHtml}</button>`
                : `<span class="issue-text">${bodyHtml}</span>`;
              return `<li><span class="issue-num ${sev}">${idx + 1}</span>${inner}</li>`;
            }).join('');
            if (badLabel) badLabel.hidden = !items.length;
          }

          // "In good shape" — collapsed by default (native <details>, no [open]);
          // less attention needed than the numbered issues above it.
          const goodWrap = document.getElementById('assignment-review-good-wrap');
          const good = document.getElementById('assignment-review-good');
          const goodCount = document.getElementById('assignment-review-good-count');
          if (goodWrap && good) {
            const items = data.whats_good || [];
            good.innerHTML = items.map((t) => `<li>${escapeHtml(t)}</li>`).join('');
            goodWrap.open = false;
            goodWrap.hidden = !items.length;
            if (goodCount) goodCount.textContent = window.tf('In good shape (%(count)s)', { count: items.length });
          }

          const comment = document.getElementById('assignment-review-comment');
          if (comment) comment.textContent = data.comment_note || '';
          panel.hidden = false;
        })
        .catch(() => {});

      // Delegated click handler for numbered issue text → scroll to + flash the matching row.
      document.addEventListener('click', (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest('.issue-text-btn') : null;
        if (!btn) return;
        ev.preventDefault();
        const itemId = btn.getAttribute('data-item-id');
        if (!itemId) return;
        const row = document.querySelector(`tr[data-item-id="${itemId}"]`);
        if (!row) return;
        row.scrollIntoView({ behavior: 'smooth', block: 'center' });
        row.classList.add('validation-row-flash');
        window.setTimeout(() => row.classList.remove('validation-row-flash'), 1800);
      });
    }
  }

  function escapeHtml(input) {
    return String(input ?? '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;');
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

