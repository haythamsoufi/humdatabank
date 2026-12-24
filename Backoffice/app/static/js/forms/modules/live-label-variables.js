/**
 * Update entry-form labels whose template variables read a text answer on this form.
 *
 * The server decides which variables are live and renders the first title.
 * This module keeps those titles in step with the current answers.
 */

import { decodeB64 } from './question-text-waf-encode.js';

const VAR_PATTERN = /\[(\w+)\]/g;

function readPayload() {
  const el = document.getElementById('live-label-variables-data');
  if (!el) return null;
  try {
    const parsed = JSON.parse(el.textContent || '{}');
    return parsed && typeof parsed === 'object' ? parsed : null;
  } catch (_e) {
    return null;
  }
}

function sourceBlock(itemId) {
  return document.querySelector(`.form-item-block[data-item-id="${itemId}"]`);
}

function sourceIsHidden(itemId) {
  const block = sourceBlock(itemId);
  if (!block) return true;
  if (block.classList.contains('relevance-hidden') || block.classList.contains('hidden')) return true;
  if (block.style && block.style.display === 'none') return true;
  const section = block.closest('[data-relevance-condition], [id^="section-container-"]');
  if (section && (section.classList.contains('relevance-hidden') || section.style.display === 'none')) {
    return true;
  }
  return false;
}

function currentSourceValue(itemId) {
  if (sourceIsHidden(itemId)) return '';
  const input = document.getElementById(`field-${itemId}`)
    || document.querySelector(`[name="field_value[${itemId}]"]`);
  if (!input) return '';
  // Native submit wraps text answers as `b64:…` in place. Labels must keep
  // showing the typed name while that wrap is on the input.
  return String(decodeB64(input.value == null ? '' : input.value)).trim();
}

function liveValue(binding) {
  const typed = currentSourceValue(binding.source_item_id);
  if (typed) return typed;
  return binding.default_value == null ? '' : String(binding.default_value);
}

function resolveTemplate(template, payload) {
  const live = payload.variables || {};
  const resolved = payload.resolved || {};
  return String(template || '').replace(VAR_PATTERN, (full, name) => {
    if (Object.prototype.hasOwnProperty.call(live, name)) {
      return liveValue(live[name]);
    }
    if (Object.prototype.hasOwnProperty.call(resolved, name)) {
      const value = resolved[name];
      return value == null ? '' : String(value);
    }
    return full;
  });
}

function applyLiveLabels(payload) {
  if (!payload || !payload.variables || !Object.keys(payload.variables).length) return;
  document.querySelectorAll('.js-live-entry-label[data-live-label-template]').forEach((node) => {
    const template = node.getAttribute('data-live-label-template') || '';
    const next = resolveTemplate(template, payload);
    if (node.textContent !== next) node.textContent = next;
  });
}

function initLiveLabelVariables() {
  const payload = readPayload();
  if (!payload || !payload.variables || !Object.keys(payload.variables).length) return;

  let scheduled = false;
  const schedule = () => {
    if (scheduled) return;
    scheduled = true;
    setTimeout(() => {
      scheduled = false;
      applyLiveLabels(payload);
    }, 0);
  };

  applyLiveLabels(payload);
  document.addEventListener('input', schedule);
  document.addEventListener('change', schedule);

  try {
    const observer = new MutationObserver(schedule);
    const root = document.getElementById('entry-form-ui') || document.body;
    observer.observe(root, {
      subtree: true,
      attributes: true,
      attributeFilter: ['class', 'style'],
    });
  } catch (_e) {
    // Relevance still updates labels on the next input or change.
  }
}

export {
  applyLiveLabels,
  currentSourceValue,
  initLiveLabelVariables,
  resolveTemplate,
  sourceIsHidden,
};
