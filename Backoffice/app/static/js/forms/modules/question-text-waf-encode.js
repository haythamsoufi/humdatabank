// WAF-safe free-text question encoding.
//
// Azure Application Gateway WAF's OWASP-managed signature rules
// (REQUEST-941-* XSS, REQUEST-942-* SQLi) scan raw request-body text for
// punctuation-heavy / HTML-like patterns. Narrative answers typed by real
// users (report text, notes, pasted rich text) can trip those rules even
// though they contain no attack payload — see
// docs/runbooks/incidents/waf-403-form-payload-refactor-guide.md.
//
// Matrix/plugin JSON is wrapped with a `b64:` prefix on the outbound
// FormData copy (see encodeWafSensitiveFormData). Hidden inputs keep raw JSON.
// This module extends that exact convention to plain `text`/`textarea`
// question answers. Server-side, the same generic decoder
// (`decode_b64_matrix_json()` in app/services/forms/processors/_common.py) is
// reused by FormItemProcessor._process_question_data — a bare string without
// the `b64:` prefix is returned unchanged, so this is backwards-compatible
// with any client that hasn't picked up this change yet (deploy-order-safe).
//
// Trade-off (intentional, documented): base64-wrapping hides these answers
// from the WAF's signature inspection, the same trade-off already accepted
// for matrix/plugin JSON. Narrative `text`/`textarea` answers are wrapped
// for both questions and indicators. Numbers, dates, and ordinary choices
// stay unwrapped.
//
// Repeat-group instances rename `field_value[id]` to
// `repeat_<sectionId>_<instance>_field_<fieldIndex>_<inputIndex>` on clone
// (see repeat-sections.js::updateRepeatFieldAttributes). Those inputs keep
// `data-question-type` on `.form-item-block`, so the selectors below cover
// both top-level and repeat free-text questions.
//
// Also wrapped (same `b64:` convention):
//   - `*_emergency_metadata` / `field_disagg_metadata[id]` hidden JSON
//   - `select[data-lookup-list-id="emergency_operations"]` display values
//     (`Name (CODE)` parentheses trip REQUEST-942-*)
//   - `select[data-allow-other="true"]` (single_choice "Other" sentinel) and
//     its sibling `.other-text-input` free-text field — see
//     question-other-option.js. The literal `__other__` sentinel value is
//     itself enough to trip the WAF (observed in prod: a
//     `repeat_<section>_<instance>_field_<index>_<inputIndex>` field set to
//     `__other__` alone, no other content, was blocked) — a double-underscore
//     token reads like the Python/PHP "dunder" magic-method names
//     (`__class__`, `__construct`, ...) that generic RCE/SSTI signatures key
//     on, so it isn't just a size/punctuation issue like the rest of this
//     module. Wrapping unconditionally sidesteps needing to prove the exact
//     rule ID.
//
// Empty unused sex/age/sexage/indirect_reach inputs are stripped from the
// outbound FormData (native submit also name-strips empty demographics via
// form-optimization.js). That cuts ~300 arguments on a typical UPR page.
// Save and Submit encode this wrap on the FormData copy only, so a blocked
// submit cannot leave `b64:` in the visible Comments field.

const FREE_TEXT_SELECTOR = [
    '.form-item-block[data-item-type="question"][data-question-type="text"] input[name^="field_value["]',
    '.form-item-block[data-item-type="question"][data-question-type="textarea"] textarea[name^="field_value["]',
    '.form-item-block[data-item-type="question"][data-question-type="text"] input[name^="repeat_"]',
    '.form-item-block[data-item-type="question"][data-question-type="textarea"] textarea[name^="repeat_"]',
    'input.other-text-input[name]',
].join(', ');

const INDICATOR_NARRATIVE_SELECTOR = [
    '.form-item-block[data-item-type="indicator"] input[type="text"][name^="field_value["]',
    '.form-item-block[data-item-type="indicator"] textarea[name^="field_value["]',
    '.form-item-block[data-item-type="indicator"] input[type="text"][name^="repeat_"]',
    '.form-item-block[data-item-type="indicator"] textarea[name^="repeat_"]',
].join(', ');

const STRUCTURED_HIDDEN_SELECTOR = [
    '.form-item-block[data-item-type="matrix"] input[type="hidden"][name]',
    '.form-item-block[data-item-type="plugin"] input[type="hidden"][name]',
].join(', ');

const JSON_HIDDEN_SELECTOR =
    'input[name$="_emergency_metadata"], input[name^="field_disagg_metadata["]';

// Covers every single_choice select that can carry the `__other__` sentinel
// (any question with "allow other" enabled), plus the emergency-operations
// lookup select specifically (its real `Name (CODE)` display value is risky
// even without "allow other" — see comment above).
const PROTECTED_SELECT_SELECTOR =
    'select[data-lookup-list-id="emergency_operations"], select[data-allow-other="true"]';

/** Empty unused disaggregation keys — safe to omit (backend treats missing = empty). */
export const EMPTY_DISAGG_NAME_RE =
    /^(?:(?:indicator|dynamic)_\d+_|repeat_\d+_\d+_field_\d+_)(?:sex_|age_|sexage_|indirect_reach$)/;

/** unescape+encodeURIComponent makes btoa() safe for non-ASCII narrative text. */
export function encodeB64(text) {
    try {
        return 'b64:' + btoa(unescape(encodeURIComponent(text)));
    } catch (_) {
        return text;
    }
}

/**
 * Inverse of encodeB64. Values without the `b64:` prefix are returned unchanged
 * so callers can pass through ordinary answers and already-decoded drafts.
 */
export function decodeB64(value) {
    if (value == null) return value;
    const text = String(value);
    if (!text.startsWith('b64:')) return value;
    try {
        return decodeURIComponent(escape(atob(text.slice(4))));
    } catch (_) {
        return value;
    }
}

/**
 * Decode a WAF wrap on a visible control. Hidden matrix/plugin payloads stay
 * wrapped because those callers already deserialize the `b64:` JSON themselves.
 */
export function decodeVisibleWafValue(element, value) {
    if (value == null || value === '') return value;
    if (element && element.type === 'hidden') return value;
    return decodeB64(value);
}

function _enabledNamedInputs(formEl, selector) {
    if (!formEl || typeof formEl.querySelectorAll !== 'function') return [];
    return Array.from(formEl.querySelectorAll(selector)).filter((el) => !el.disabled && el.name);
}

export function findFreeTextQuestionInputs(formEl) {
    return _enabledNamedInputs(formEl, FREE_TEXT_SELECTOR);
}

export function findStructuredPayloadInputs(formEl) {
    return _enabledNamedInputs(formEl, STRUCTURED_HIDDEN_SELECTOR).filter((el) => {
        const name = el.name || '';
        return name.startsWith('field_value[') || name.startsWith('repeat_');
    });
}

export function findWafSensitiveInputs(formEl) {
    return [
        ...findFreeTextQuestionInputs(formEl),
        ..._enabledNamedInputs(formEl, INDICATOR_NARRATIVE_SELECTOR),
        ..._enabledNamedInputs(formEl, JSON_HIDDEN_SELECTOR),
        ..._enabledNamedInputs(formEl, PROTECTED_SELECT_SELECTOR),
        ...findStructuredPayloadInputs(formEl),
    ];
}

/**
 * Drop empty unused sex/age/sexage/indirect_reach keys and empty file parts
 * from a FormData snapshot. Does not touch total_value / standard_value /
 * reporting_mode (those keys being present vs empty is meaningful).
 */
export function pruneEmptyWafRiskFields(formData) {
    if (!formData || typeof formData.entries !== 'function') return formData;
    const toDelete = [];
    for (const [key, value] of formData.entries()) {
        if (typeof File !== 'undefined' && value instanceof File) {
            if (!value.name && value.size === 0) toDelete.push(key);
            continue;
        }
        if (value !== '' && value != null) continue;
        if (EMPTY_DISAGG_NAME_RE.test(key)) toDelete.push(key);
    }
    toDelete.forEach((key) => formData.delete(key));
    return formData;
}

/**
 * Base64-wrap WAF-sensitive values already copied into `formData`.
 * Visible inputs stay unchanged: the wrap exists only on the outbound payload.
 */
export function encodeWafSensitiveFormData(formEl, formData) {
    if (!formEl || !formData || typeof formData.has !== 'function') return formData;
    findWafSensitiveInputs(formEl).forEach((input) => {
        if (!input.name || !formData.has(input.name)) return;
        const values = formData.getAll(input.name);
        if (values.length !== 1 || typeof values[0] !== 'string') return;
        const value = values[0];
        if (!value || value.startsWith('b64:')) return;
        formData.set(input.name, encodeB64(value));
    });
    return formData;
}

/**
 * Base64-wrap the *current* value of every free-text question input, in
 * place, on the live DOM element.
 *
 * Returns a `restore()` function that puts the original human-readable text
 * back into those same elements. Callers whose page stays open after this
 * (AJAX autosave) MUST call `restore()` as soon as they've read the mutated
 * value (e.g. right after `new FormData(form)`) — otherwise the visible
 * input/textarea would show base64 garbage to the user. Callers that trigger
 * a real browser navigation (native form submit) do not need to call
 * `restore()` since the page unloads before a repaint could show it.
 *
 * Save and Submit no longer use this in-place wrap. They encode the outbound
 * FormData instead, so a blocked submit cannot leave `b64:` in the UI.
 */
function _encodeSelectInPlace(select, wrapped) {
    // Setting select.value to a string that matches no <option> clears the
    // control in browsers. Add a temporary option, then restore/remove it.
    let option = Array.from(select.options).find((o) => o.value === wrapped);
    let created = false;
    if (!option) {
        option = document.createElement('option');
        option.value = wrapped;
        option.hidden = true;
        option.dataset.wafTemp = '1';
        select.appendChild(option);
        created = true;
    }
    select.value = wrapped;
    return function restoreSelect() {
        try {
            if (created && option.parentNode) option.remove();
        } catch (_) { /* no-op */ }
    };
}

export function encodeFreeTextQuestionFields(formEl) {
    const inputs = findWafSensitiveInputs(formEl);
    const originalValues = new Map();
    const extraRestores = [];

    inputs.forEach((input) => {
        const value = input.value;
        if (!value) return; // nothing to protect on an empty field
        if (typeof value === 'string' && value.startsWith('b64:')) return; // already wrapped
        originalValues.set(input, value);
        const wrapped = encodeB64(value);
        if (input.tagName === 'SELECT') {
            extraRestores.push(_encodeSelectInPlace(input, wrapped));
        } else {
            input.value = wrapped;
        }
    });

    return function restoreFreeTextQuestionFields() {
        extraRestores.forEach((fn) => {
            try { fn(); } catch (_) { /* no-op */ }
        });
        originalValues.forEach((value, input) => {
            try { input.value = value; } catch (_) { /* no-op */ }
        });
    };
}

