import { compareCondition } from '../../lib/condition-operators.js';
import { debugLog, debugWarn } from './debug.js';
// Use both helpers: getCurrentFieldValue always prefers live DOM values.
import { getCurrentFieldValue, getFieldValue } from './field-management.js';
import { SUM_CONDITION, evaluateSumCondition } from './sum-condition.js';

const MODULE_NAME = 'conditions';

// Prevent re-entrant full-form relevance scans. In large forms (especially with dynamic indicators),
// programmatic clearing can trigger many `change` events which would otherwise cause runaway loops.
let __isCheckingAll = false;
let __pendingCheckAll = false;
let __scheduledCheckAll = false;
let __checkAllPasses = 0;
const __MAX_CHECK_ALL_PASSES = 5;

// ---- Plugin-dependency gating ----
// Some relevance rules depend on API-backed plugin variables/measures (e.g. Emergency Operations).
// If we evaluate those conditions too early, we can incorrectly hide fields/sections and (worse)
// clear values before the plugin has populated its data. We therefore *skip* evaluation for
// plugin-dependent elements until plugin data is marked ready.
let __pluginDeps = null; // { pluginBaseFieldIds:Set, variableNames:Set }
let __pluginDepsReady = true;
let __afterPluginReadyRecheckScheduled = false;

// Short-lived DOM lookup cache for one relevance pass. Cleared afterwards so
// later field edits still read live values.
let __passCache = null;

function beginPassCache() {
    __passCache = {
        pluginFieldIds: new Map(),
        resolvedIds: new Map(),
        fieldValues: new Map(),
        hiddenInputs: null,
        parsedConditions: new WeakMap(),
    };
}

function endPassCache() {
    __passCache = null;
}

function readCurrentFieldValue(fieldId) {
    if (!__passCache) return getCurrentFieldValue(fieldId);
    const key = String(fieldId);
    if (__passCache.fieldValues.has(key)) return __passCache.fieldValues.get(key);
    const value = getCurrentFieldValue(fieldId);
    __passCache.fieldValues.set(key, value);
    return value;
}

function repeatScope(element) {
    return element && typeof element.closest === 'function' ? element.closest('.repeat-entry') : null;
}

function fieldBlockFor(fieldId, scopeElement) {
    const id = String(fieldId ?? '');
    if (!id) return null;
    const scope = repeatScope(scopeElement);
    if (scope) {
        const local = scope.querySelector(`.form-item-block[data-item-id="${id}"]`);
        if (local) return local;
    }
    return document.querySelector(`.form-item-block[data-item-id="${id}"]`);
}

function readBlockValue(block, conditionType) {
    if (!block) return null;
    const boxes = Array.from(block.querySelectorAll('input[type="checkbox"]'));
    const wantsList = conditionType === 'contains' || conditionType === 'not_contains';
    if (boxes.length) {
        const yesNo = boxes.filter((box) => box.value === 'yes' || box.value === 'no');
        if (yesNo.length && !wantsList) {
            const checked = yesNo.find((box) => box.checked);
            return checked ? checked.value : null;
        }
        const selected = boxes.filter((box) => box.checked).map((box) => box.value);
        if (wantsList || boxes.length > 2) return selected;
        return selected[0] || null;
    }
    const input = block.querySelector('input:not([type="checkbox"]):not([type="radio"]), select, textarea');
    if (!input) return null;
    if (input.dataset && input.dataset.numeric === 'true') {
        if (input.value === '') return null;
        const unformatted = typeof window.__numericUnformat === 'function'
            ? window.__numericUnformat(input.value)
            : String(input.value).replace(/,/g, '').replace(/'/g, '');
        const numValue = parseFloat(unformatted);
        return isNaN(numValue) ? null : numValue;
    }
    return input.value || null;
}

function readConditionFieldValue(fieldId, scopeElement, conditionType) {
    const block = fieldBlockFor(fieldId, scopeElement);
    if (block && (repeatScope(scopeElement) || conditionType === 'contains' || conditionType === 'not_contains')) {
        return readBlockValue(block, conditionType);
    }
    return readCurrentFieldValue(fieldId);
}

function invalidateFieldValueCache() {
    if (__passCache) __passCache.fieldValues.clear();
}

function parsedRelevanceCondition(el) {
    const raw = el.getAttribute('data-relevance-condition');
    if (!raw) return null;
    if (__passCache) {
        const cached = __passCache.parsedConditions.get(el);
        if (cached && cached.raw === raw) return cached.parsed;
        const parsed = parseConditionPayloadMaybe(raw);
        __passCache.parsedConditions.set(el, { raw, parsed });
        return parsed;
    }
    return parseConditionPayloadMaybe(raw);
}

function allHiddenInputs() {
    if (__passCache) {
        if (!__passCache.hiddenInputs) {
            __passCache.hiddenInputs = Array.from(document.querySelectorAll('input[type="hidden"]'));
        }
        return __passCache.hiddenInputs;
    }
    return Array.from(document.querySelectorAll('input[type="hidden"]'));
}

function _cssEscape(value) {
    try {
        if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(String(value));
    } catch (_e) { /* ignore */ }
    // Minimal fallback: escape quotes/backslashes for attribute selectors
    return String(value).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
}

/**
 * Detect whether a raw item_id refers to a plugin field container (by data-field-id).
 * This is important because plugin field values (e.g. data-operations-count) arrive async
 * and should be gated behind data-plugin-data-ready.
 */
function isPluginFieldId(rawId) {
    const id = String(rawId ?? '').trim();
    if (!id) return false;
    if (__passCache && __passCache.pluginFieldIds.has(id)) {
        return __passCache.pluginFieldIds.get(id);
    }
    let found = false;
    try {
        const esc = _cssEscape(id);
        // The entry form always renders a `.plugin-field-container` with `data-field-id="<id>"` for plugin fields.
        const el = document.querySelector(`.plugin-field-container[data-field-id="${esc}"]`);
        found = !!el;
    } catch (_e) {
        found = false;
    }
    if (__passCache) __passCache.pluginFieldIds.set(id, found);
    return found;
}

/**
 * Map a numeric condition item_id / value_field_id to the data-item-id used in the DOM.
 *
 * The entry form renders `data-item-id="{{ field.id }}"` (bare number). Form-builder
 * preview and some tests use `question_<id>` / `indicator_<id>` / `document_field_<id>`.
 * Prefer the first match that actually exists so getCurrentFieldValue is called with
 * an ID it can resolve — `question_961` will not find `indicator_961_total_value`.
 */
function resolveNumericFieldId(rawId) {
    const raw = (rawId === null || rawId === undefined) ? '' : String(rawId);
    const numericId = parseInt(raw, 10);
    if (!Number.isFinite(numericId)) return raw;

    if (__passCache && __passCache.resolvedIds.has(raw)) {
        return __passCache.resolvedIds.get(raw);
    }

    const possibleIds = [
        raw,
        `question_${numericId}`,
        `indicator_${numericId}`,
        `document_field_${numericId}`,
    ];

    let resolved = raw;
    let matched = false;
    for (const possibleId of possibleIds) {
        if (document.querySelector(`[data-item-id="${possibleId}"]`)) {
            resolved = possibleId;
            matched = true;
            break;
        }
    }

    if (!matched) {
        for (const possibleId of possibleIds) {
            const testValue = readCurrentFieldValue(possibleId);
            if (testValue !== null && testValue !== undefined) {
                resolved = possibleId;
                matched = true;
                break;
            }
        }
    }

    // Last resort: keep the bare numeric id. getCurrentFieldValue("961") looks up
    // indicator_961_total_value; defaulting to question_961 does not.
    if (__passCache) __passCache.resolvedIds.set(raw, resolved);
    return resolved;
}

function requestRelevanceRecheck(reason = 'unspecified') {
    __pendingCheckAll = true;
    if (__scheduledCheckAll) return;
    __scheduledCheckAll = true;
    setTimeout(() => {
        __scheduledCheckAll = false;
        // Only run if something actually requested it.
        if (!__pendingCheckAll) return;
        checkAllRelevanceConditions({ reason });
    }, 0);
}

// Expose a safe, debounced API for other modules (e.g. yes/no checkbox handlers).
window.requestRelevanceRecheck = requestRelevanceRecheck;

function withBulkClearSuppressed(fn) {
    const prev = window.__ifrcConditionsIsClearing === true;
    window.__ifrcConditionsIsClearing = true;
    try {
        return fn();
    } finally {
        window.__ifrcConditionsIsClearing = prev;
    }
}

// Utility to hide/show the wrapper that the layout system creates around every form-item-block.
// This prevents blank vertical space when a field is hidden by relevance conditions.
function setWrapperVisibility(fieldElement, shouldShow) {
    if (!fieldElement) return;
    const wrapper = fieldElement.parentElement; // wrapper created in layout.js
    if (!wrapper) return;

    // Ensure we target the specific wrapper generated by layout.js.
    // Those wrappers always include the utility classes 'flex-shrink-0' and 'min-w-0'.
    if (!wrapper.classList.contains('flex-shrink-0') || !wrapper.classList.contains('min-w-0')) {
        return; // Do not manipulate higher-level containers.
    }

    // Only act if the wrapper actually contains this element (safety check)
    if (!wrapper.contains(fieldElement)) return;

    // Toggle visibility via both inline style and the Tailwind `hidden` class so layout.js helpers work together

    if (shouldShow) {
        const wrapperHidden = wrapper.classList.contains('hidden') || wrapper.style.display === 'none';
        if (wrapperHidden) {
            wrapper.classList.remove('hidden');
            wrapper.style.display = '';
        }

        // Ensure its row container is also visible (layout.js may have hidden it)
        const rowDiv = wrapper.parentElement;
        if (rowDiv && (rowDiv.classList.contains('hidden') || rowDiv.style.display === 'none')) {
            rowDiv.classList.remove('hidden');
            rowDiv.style.display = '';
        }
    } else {
        const wrapperAlreadyHidden = wrapper.classList.contains('hidden') && wrapper.style.display === 'none';
        if (!wrapperAlreadyHidden) {
            wrapper.classList.add('hidden');
            wrapper.style.display = 'none';
        }

        // If all wrappers in the same row are hidden, hide the entire row to remove vertical gap
        const rowDiv = wrapper.parentElement;
        if (rowDiv && !(rowDiv.classList.contains('hidden') && rowDiv.style.display === 'none')) {
            const allHidden = Array.from(rowDiv.children).every(child => child.classList.contains('hidden'));
            if (allHidden) {
                rowDiv.classList.add('hidden');
                rowDiv.style.display = 'none';
            }
        }
    }
}

// ---- Generic plugin variable helpers ----
// Plugins may publish variables into `window.__ifrcPluginVariables` and dispatch `pluginVariablesUpdated`.
function normalizeVariableToken(raw) {
    const s = String(raw || '').trim();
    if (!s) return null;
    // Explicit variable prefix (recommended for future rules)
    if (s.startsWith('var:')) {
        const k = s.slice('var:'.length).trim();
        return k ? k : null;
    }
    // Bracketed variables like "[EO1]" / "[SOME_VAR]"
    const m = s.match(/^\[([A-Za-z0-9_:-]+)\]$/);
    return m ? m[1] : null;
}

function getPluginVariable(name) {
    const k = String(name || '').trim();
    if (!k) return null;
    try {
        const vars = (window && window.__ifrcPluginVariables && typeof window.__ifrcPluginVariables === 'object')
            ? window.__ifrcPluginVariables
            : null;
        if (!vars) return null;
        const v = vars[k];
        return (v === undefined || v === null) ? null : v;
    } catch (_e) {
        return null;
    }
}

function parseConditionPayloadMaybe(raw) {
    // Conditions can be stored as:
    // - JSON object string: {"logic":"AND","conditions":[...]}
    // - Double-encoded JSON string: "\"{\\\"logic\\\":\\\"AND\\\",...}\""
    // We normalize to an object when possible.
    if (raw == null) return null;
    let v = raw;
    // Fast path: already an object
    if (typeof v === 'object') return v;
    if (typeof v !== 'string') return null;

    // Try up to 3 parses (covers double/triple encoding in some templates)
    for (let i = 0; i < 3; i++) {
        try {
            const parsed = JSON.parse(v);
            if (parsed && typeof parsed === 'object') return parsed;
            if (typeof parsed === 'string') {
                v = parsed;
                continue;
            }
            return null;
        } catch (_e) {
            return null;
        }
    }
    return null;
}

function resolveVariablePlaceholders(text) {
    if (typeof text !== 'string') return text;
    if (text.indexOf('[') === -1) return text;
    return text.replace(/\[([A-Za-z0-9_:-]+)\]/g, (_m, key) => {
        const v = getPluginVariable(key);
        return (v != null && String(v).trim() !== '') ? String(v) : `[${key}]`;
    });
}

function parsePluginMeasureId(itemId) {
    const s = String(itemId || '');
    if (!s.startsWith('plugin_')) return null;
    const parts = s.split('_');
    if (parts.length < 3) return null;
    return { baseFieldId: parts[1], measureId: parts.slice(2).join('_') };
}

function isPluginDataReady(baseFieldId) {
    const id = String(baseFieldId || '');
    if (!id) return true;
    // If the plugin field isn't present in DOM, don't block relevance initialization.
    const el = document.querySelector(`[data-field-id="${id}"]`) || document.querySelector(`.plugin-field-container[data-field-id="${id}"]`);
    if (!el) return true;
    const v = el.getAttribute('data-plugin-data-ready') || (el.dataset ? el.dataset.pluginDataReady : null);
    return String(v || '').toLowerCase() === 'true';
}

function collectPluginDepsFromConditions() {
    const deps = { pluginBaseFieldIds: new Set(), variableNames: new Set() };
    const elements = document.querySelectorAll('[data-relevance-condition]');
    for (const el of elements) {
        const raw = el.getAttribute('data-relevance-condition');
        if (!raw) continue;
        try {
            const parsed = parseConditionPayloadMaybe(raw);
            const conditions = parsed?.conditions;
            if (!Array.isArray(conditions)) continue;
            for (const c of conditions) {
                const itemId = c?.item_id;
                const m = parsePluginMeasureId(itemId);
                if (m && m.baseFieldId) deps.pluginBaseFieldIds.add(String(m.baseFieldId));
                // Also treat direct references to plugin field IDs as plugin deps (e.g. item_id = "12345").
                // This covers plugin fields that publish their values via data-* attributes asynchronously.
                if (itemId !== null && itemId !== undefined && isPluginFieldId(itemId)) {
                    deps.pluginBaseFieldIds.add(String(itemId));
                }
                const token = normalizeVariableToken(itemId);
                if (token) deps.variableNames.add(token);
                const val = c?.value;
                if (typeof val === 'string') {
                    const matches = val.match(/\[([A-Za-z0-9_:-]+)\]/g) || [];
                    for (const mm of matches) {
                        const key = mm.replace(/^\[/, '').replace(/\]$/, '');
                        if (key) deps.variableNames.add(key);
                    }
                }
            }
        } catch (_e) {
            // ignore parse failures
        }
    }
    return deps;
}

function elementDependsOnPlugin(el) {
    if (!el || typeof el.getAttribute !== 'function') return false;
    const raw = el.getAttribute('data-relevance-condition');
    if (!raw) return false;
    try {
        const parsed = parsedRelevanceCondition(el);
        const conditions = parsed?.conditions;
        if (!Array.isArray(conditions)) return false;
        for (const c of conditions) {
            const itemId = c?.item_id;
            if (typeof itemId === 'string') {
                if (itemId.startsWith('plugin_')) return true;
                if (normalizeVariableToken(itemId)) return true;
                // Direct plugin field reference (by data-field-id)
                if (isPluginFieldId(itemId)) return true;
            } else if (typeof itemId === 'number') {
                if (isPluginFieldId(itemId)) return true;
            }
            const val = c?.value;
            if (typeof val === 'string' && /\[([A-Za-z0-9_:-]+)\]/.test(val)) {
                // bracketed placeholders like [EO1] in expected values
                return true;
            }
        }
    } catch (_e) {
        // ignore
    }
    return false;
}

function isPluginVariableReady(k) {
    // A plugin variable is "ready" if:
    // 1. It has been published to window.__ifrcPluginVariables (not null/undefined), AND
    // 2. Either no readiness-marker Set exists (older plugins without the marker are trusted),
    //    OR the marker Set exists and the key is in it.
    //
    // The readiness marker (window.__ifrcPluginVariablesReady) is written by plugins when they
    // publish their variables synchronously from real data — AFTER they are fully loaded.
    // This prevents a race where a placeholder publishes EO1='' before the API call returns,
    // making isDepsReadyNow() incorrectly consider the variable "ready" ('' !== null).
    const v = getPluginVariable(k);
    if (v === null || v === undefined) return false;
    try {
        const readySet = window.__ifrcPluginVariablesReady;
        // If the marker Set exists, require this key to be in it.
        // If it doesn't exist at all, assume readiness (backward-compat with plugins that
        // don't yet write the marker).
        if (readySet instanceof Set) return readySet.has(k);
    } catch (_e) { /* ignore */ }
    return true;
}

function isDepsReadyNow(deps) {
    if (!deps) return true;
    const ids = Array.from(deps.pluginBaseFieldIds || []);
    const vars = Array.from(deps.variableNames || []);
    const pluginReady = ids.every((id) => isPluginDataReady(id));
    const varsReady = vars.every((k) => isPluginVariableReady(k));
    // If there are no vars, only require plugin measures readiness.
    return pluginReady && (vars.length ? varsReady : true);
}

function waitForPluginDepsReady({ timeoutMs = 20000 } = {}) {
    const deps = collectPluginDepsFromConditions();
    const ids = Array.from(deps.pluginBaseFieldIds);
    const vars = Array.from(deps.variableNames);
    const start = Date.now();

    const isReadyNow = () => {
        const pluginReady = ids.every((id) => isPluginDataReady(id));
        // Use isPluginVariableReady: requires both presence in __ifrcPluginVariables AND
        // confirmation via the readiness marker (if present) that a data-ready plugin published it.
        const varsReady = vars.every((k) => isPluginVariableReady(k));
        return pluginReady && (vars.length ? varsReady : true);
    };

    if (isReadyNow()) {
        return Promise.resolve({ ready: true, waitedMs: 0, deps });
    }

    return new Promise((resolve) => {
        let done = false;
        const finish = (ready) => {
            if (done) return;
            done = true;
            cleanup();
            resolve({ ready, waitedMs: Date.now() - start, deps });
        };

        const onAnySignal = () => {
            if (isReadyNow()) finish(true);
        };

        const cleanup = () => {
            try { document.removeEventListener('pluginDataReady', onAnySignal); } catch (_e) {}
            try { document.removeEventListener('pluginVariablesUpdated', onAnySignal); } catch (_e) {}
            if (poll) clearInterval(poll);
            if (to) clearTimeout(to);
        };

        // Event-driven wakeups (best effort)
        document.addEventListener('pluginDataReady', onAnySignal);
        document.addEventListener('pluginVariablesUpdated', onAnySignal);

        // Poll as a fallback (covers cases where attributes change without events)
        const poll = setInterval(() => onAnySignal(), 250);
        const to = setTimeout(() => finish(isReadyNow()), timeoutMs);
    });
}

export function initConditions() {
    debugLog(MODULE_NAME, '\n🔧 INITIALIZING CONDITIONS MODULE');

    // Log existing data if available
    if (window.existingData) {
        debugLog(MODULE_NAME, `📊 Existing data loaded: ${Object.keys(window.existingData).length} fields`);
    }


    // Add CSS to hide conditional fields by default (prevents flash)
    addConditionalFieldsCSS();

    // IMMEDIATELY hide fields that should be hidden (before any delays)
    hideFieldsWithConditionsImmediately();

    // Automatic debugging on startup
    setTimeout(() => {
        debugFieldValues();
        debugRelevanceSetup();
    }, 100);

    setupFieldListeners();

    // Generic plugin variable updates (published via window.__ifrcPluginVariables)
    document.addEventListener('pluginVariablesUpdated', function(event) {
        debugLog(MODULE_NAME, '🔌 CONDITIONS: pluginVariablesUpdated event received!', event.detail);
        // Recompute readiness snapshot (events can arrive before our wait promise resolves)
        try { __pluginDepsReady = isDepsReadyNow(__pluginDeps || collectPluginDepsFromConditions()); } catch (_e) { /* ignore */ }
        // Re-evaluate all conditions after a short delay to ensure DOM/attributes are updated
        setTimeout(() => {
            debugLog(MODULE_NAME, '🔌 CONDITIONS: About to re-evaluate all conditions (pluginVariablesUpdated)');
            checkAllRelevanceConditions({ reason: 'pluginVariablesUpdated' });
        }, 50);
    });

    // Explicit plugin readiness signals (covers plugin measures like plugin_<id>_operations_count).
    document.addEventListener('pluginDataReady', function(event) {
        debugLog(MODULE_NAME, '🔌 CONDITIONS: pluginDataReady event received!', event.detail);
        // Recompute readiness snapshot (events can arrive before our wait promise resolves)
        try { __pluginDepsReady = isDepsReadyNow(__pluginDeps || collectPluginDepsFromConditions()); } catch (_e) { /* ignore */ }
        // Re-evaluate all conditions after a short delay to ensure DOM/attributes are updated
        setTimeout(() => {
            debugLog(MODULE_NAME, '🔌 CONDITIONS: About to re-evaluate all conditions (pluginDataReady)');
            checkAllRelevanceConditions({ reason: 'pluginDataReady' });
        }, 50);
    });

    // Some plugins (e.g. Emergency Operations) signal updates via `operationsCountUpdated`.
    // Even when conditions do not use `plugin_<id>_...` ids, their values may still be read from
    // data attributes on the plugin field container, so we must re-evaluate when they change.
    document.addEventListener('operationsCountUpdated', function(event) {
        debugLog(MODULE_NAME, '🔌 CONDITIONS: operationsCountUpdated event received!', event.detail);
        // Re-evaluate after a short delay to allow attribute/DOM updates to settle.
        setTimeout(() => {
            requestRelevanceRecheck('operationsCountUpdated');
        }, 50);
    });

    // When the user changes page, re-evaluate relevance so sections on the NEW page that are
    // relevance-visible get their display property removed (pagination already hid others).
    // This fixes sections with plugin-based conditions not showing when navigating to their page.
    document.addEventListener('ifrc:pagination:pageChanged', function(event) {
        const detail = event?.detail || {};
        debugLog(MODULE_NAME, '🔌 CONDITIONS: ifrc:pagination:pageChanged received', detail);
        setTimeout(() => {
            checkAllRelevanceConditions({ reason: 'pagination:pageChanged', pageNumber: detail.pageNumber });
        }, 0);
    });

    // Initial relevance condition check on page load:
    // wait (briefly) for API-backed plugin values to arrive so conditions don't evaluate "false" too early.
    const readyPromise = (async () => {
        // Snapshot deps early so other callers can gate immediately.
        try {
            __pluginDeps = collectPluginDepsFromConditions();
            __pluginDepsReady = isDepsReadyNow(__pluginDeps);
        } catch (_e) {
            __pluginDeps = null;
            __pluginDepsReady = true;
        }

        const readiness = await waitForPluginDepsReady({ timeoutMs: 20000 });
        try {
            __pluginDeps = readiness.deps;
            __pluginDepsReady = !!readiness.ready;
        } catch (_e) {
            // ignore
        }
        if (!readiness.ready) {
            debugWarn(MODULE_NAME, `⚠️ Plugin deps not fully ready after ${readiness.waitedMs}ms; running relevance check anyway.`);
        } else {
            debugLog(MODULE_NAME, `✅ Plugin deps ready after ${readiness.waitedMs}ms; running initial relevance check.`);
        }

        checkAllRelevanceConditions({ reason: 'initial:after-plugin-ready', pluginReadiness: readiness });

        // Show current state after initial check
        setTimeout(() => {
            debugCurrentRelevanceState();
        }, 100);
    })();

    // Expose for the form loader gate
    try { window.__ifrcConditionsReady = readyPromise; } catch (_e) { /* ignore */ }
    return readyPromise;
}

function addConditionalFieldsCSS() {
    debugLog(MODULE_NAME, '⚡ Adding CSS to prevent conditional field flash');
    const style = document.createElement('style');
    style.textContent = `
        /* Hide fields with relevance conditions by default to prevent flash */
        [data-relevance-condition] {
            opacity: 0;
            transition: opacity 0.1s ease-in-out;
        }

        /* Show fields once they've been processed */
        [data-relevance-condition].relevance-processed {
            opacity: 1;
        }

        /* Ensure fields that should be hidden stay hidden */
        [data-relevance-condition].relevance-hidden {
            display: none !important;
            opacity: 0;
        }

        /* Ensure fields that should be visible are visible */
        [data-relevance-condition].relevance-visible {
            display: block;
            opacity: 1;
        }

        /* Section-specific styles */
        div[id^="section-container-"][data-relevance-condition].relevance-hidden {
            display: none !important;
        }

        div[id^="section-container-"][data-relevance-condition].relevance-visible {
            display: block !important;
        }
    `;
    document.head.appendChild(style);
    debugLog(MODULE_NAME, '✅ Conditional fields and sections CSS added');
}

function hideFieldsWithConditionsImmediately() {
    debugLog(MODULE_NAME, '\n⚡ IMMEDIATE FIELD HIDING (preventing flash)');

    const elementsWithConditions = document.querySelectorAll('[data-relevance-condition]');
    debugLog(MODULE_NAME, `Found ${elementsWithConditions.length} elements with conditions to evaluate immediately`);

    elementsWithConditions.forEach(element => {
        // Section containers are identified by their ID pattern, regardless of data-item-id
        const sectionId = element.id && element.id.startsWith('section-container-') ? element.id.replace('section-container-', '') : null;
        const fieldId = !sectionId ? element.getAttribute('data-item-id') : null;
        const condition = element.getAttribute('data-relevance-condition');

        try {
            // If this element's condition depends on API-backed plugin variables/measures and those are
            // not ready yet, do not evaluate now. Keep hidden (no value clearing) until plugin readiness.
            const dependsOnPlugin = elementDependsOnPlugin(element);
            const pluginReady = dependsOnPlugin ? isDepsReadyNow(__pluginDeps || collectPluginDepsFromConditions()) : true;

            if (dependsOnPlugin && !pluginReady) {
                element.classList.add('relevance-hidden');
                element.classList.add('relevance-processed');

                if (fieldId) {
                    setWrapperVisibility(element, false);
                    debugLog(MODULE_NAME, `  ⏳ Deferred relevance eval (plugin deps pending) for field ${fieldId}; kept hidden (values preserved)`);
                } else if (sectionId) {
                    element.style.display = 'none';
                    updateSectionNavigation(sectionId, false);
                    debugLog(MODULE_NAME, `  ⏳ Deferred relevance eval (plugin deps pending) for section ${sectionId}; kept hidden (values preserved)`);
                }
                return;
            }

            const conditionData = JSON.parse(condition);
            const shouldBeHidden = !evaluateConditionsQuietly(conditionData, element);

            if (shouldBeHidden) {
                element.classList.add('relevance-hidden');

                if (fieldId) {
                    // IMPORTANT: Do NOT clear values during initial render to preserve
                    // values loaded from the server. Values will be cleared later only
                    // when the field is actively hidden due to a user interaction.
                    debugLog(MODULE_NAME, `  ⚡ Immediately hid field ${fieldId} (values preserved)`);
                    // Also hide its wrapper to remove empty space
                    setWrapperVisibility(element, false);
                } else if (sectionId) {
                    element.style.display = 'none';
                    debugLog(MODULE_NAME, `  ⚡ Immediately hid section ${sectionId} (values preserved)`);
                    // Update navigation
                    updateSectionNavigation(sectionId, false);
                }
            } else {
                if (fieldId) {
                    // Ensure wrapper is visible if field should be visible initially
                    setWrapperVisibility(element, true);
                } else if (sectionId) {
                    element.style.display = '';
                    updateSectionNavigation(sectionId, true);
                }
            }
        } catch (e) {
            const elementDesc = fieldId ? `field ${fieldId}` : `section ${sectionId}`;
            debugWarn(MODULE_NAME, `Error during immediate hiding of ${elementDesc}:`, e);
        }
    });

    debugLog(MODULE_NAME, '⚡ Immediate field and section hiding complete');
}

function evaluateConditionsQuietly(conditionData, scopeElement) {
    // Parse JSON if it's a string, otherwise use as-is
    let parsedData;
    try {
        if (typeof conditionData === 'string') {
            parsedData = JSON.parse(conditionData);
        } else {
            parsedData = conditionData;
        }
    } catch (e) {
        return true; // Default to visible on parse error
    }

    const conditions = parsedData?.conditions;
    if (!parsedData || !conditions || !Array.isArray(conditions)) {
        return true; // Default to visible
    }

    const results = conditions.map(condition => {
        return evaluateSingleConditionQuietly(condition, scopeElement);
    });

    // Apply logic (AND/OR)
    return parsedData.logic === 'OR'
        ? results.some(result => result === true)
        : results.every(result => result === true);
}

function evaluateSingleConditionQuietly(condition, scopeElement) {
    const { condition_type, item_id, value: expectedValue } = condition;

    // Handle plugin measures - extract the base field ID
    let fieldId = item_id;
    let isPluginMeasure = false;

    if (parsePluginMeasureId(item_id)) {
        isPluginMeasure = true;
        fieldId = item_id; // pass full id so plugin measure data attribute is resolved
    }

    // Get the actual value from the field (prefer live value quietly).
    // If item_id is a variable token like "[SOME_VAR]" or "var:SOME_VAR", treat it as a plugin variable.
    const varKey = normalizeVariableToken(item_id);
    const actualValue = varKey ? getPluginVariable(varKey) : readConditionFieldValue(fieldId, scopeElement, condition_type);
    const resolvedExpectedValue = resolveVariablePlaceholders(expectedValue);

    // Debug plugin measures even in quiet mode
    if (isPluginMeasure) {
        debugLog(MODULE_NAME, `🔌 QUIET MODE: Plugin measure ${item_id} -> fieldId: ${fieldId}, value: "${actualValue}"`);
    }

    return compareCondition(condition_type, actualValue, resolvedExpectedValue) === true;
}

function debugFieldValues() {
    debugLog(MODULE_NAME, '\n🔍 === AUTOMATIC FIELD VALUE DEBUGGING ===');

    // Get all fields with relevance conditions and debug their referenced fields
    const fieldsWithConditions = document.querySelectorAll('[data-relevance-condition]');
    const referencedFieldIds = new Set();

    fieldsWithConditions.forEach(field => {
        const condition = field.getAttribute('data-relevance-condition');
        try {
            const conditionData = JSON.parse(condition);
            // Use defensive condition access like in evaluateConditions
            const conditions = conditionData.conditions || conditionData['conditions'];
            if (conditions && Array.isArray(conditions)) {
                conditions.forEach(cond => {
                    if (cond.item_id) {
                        referencedFieldIds.add(cond.item_id);
                    }
                });
            }
        } catch (e) {
            // Skip invalid conditions
        }
    });

    debugLog(MODULE_NAME, `📊 Analyzing ${referencedFieldIds.size} referenced fields:`);

    referencedFieldIds.forEach(fieldId => {
        debugLog(MODULE_NAME, `\n📋 Field ${fieldId} Analysis:`);

        // Test getFieldValue function
        const retrievedValue = getFieldValue(fieldId);
        debugLog(MODULE_NAME, `  🔍 getFieldValue("${fieldId}") result: "${retrievedValue}"`);

        // Show what data keys exist for this field
        const normalizedFieldId = fieldId.toString().replace(/^indicator_/, '');
        const dataKey = `field_value[${normalizedFieldId}]`;

        if (window.existingData && window.existingData[dataKey]) {
            debugLog(MODULE_NAME, `  📦 Found existing data (key: ${dataKey}):`, window.existingData[dataKey]);
        } else {
            debugLog(MODULE_NAME, `  📭 No existing data found (searched key: ${dataKey})`);
        }
    });

    debugLog(MODULE_NAME, '=== END FIELD VALUE DEBUGGING ===\n');
}

function debugRelevanceSetup() {
    debugLog(MODULE_NAME, '\n🔧 === AUTOMATIC RELEVANCE SETUP DEBUGGING ===');

    const fieldsWithConditions = document.querySelectorAll('[data-relevance-condition]');
    debugLog(MODULE_NAME, `📋 Found ${fieldsWithConditions.length} fields with relevance conditions:`);

    fieldsWithConditions.forEach((field, index) => {
        const fieldId = field.getAttribute('data-item-id');
        const condition = field.getAttribute('data-relevance-condition');
        const isVisible = field.style.display !== 'none' && !field.classList.contains('hidden');

        debugLog(MODULE_NAME, `\n${index + 1}. Field ${fieldId}:`);
        debugLog(MODULE_NAME, `   👁️ Currently visible: ${isVisible}`);
        debugLog(MODULE_NAME, `   📝 Condition:`, condition);

        try {
            const conditionData = JSON.parse(condition);
            debugLog(MODULE_NAME, `   ✅ Parsed conditions:`, conditionData);

            // Use defensive condition access
            const conditions = conditionData.conditions || conditionData['conditions'];
            if (conditions && Array.isArray(conditions)) {
                conditions.forEach((cond, condIndex) => {
                    debugLog(MODULE_NAME, `   📌 Condition ${condIndex + 1}: ${cond.condition_type} on field ${cond.item_id}`);

                    // Check if the referenced field exists
                    const referencedField = document.querySelector(`[data-item-id="${cond.item_id}"]`);
                    if (referencedField) {
                        debugLog(MODULE_NAME, `     ✅ Referenced field ${cond.item_id} exists in DOM`);
                    } else {
                        debugLog(MODULE_NAME, `     ❌ Referenced field ${cond.item_id} NOT found in DOM`);
                    }
                });
            }
        } catch (e) {
            debugLog(MODULE_NAME, `   ❌ Parse error:`, e.message);
        }
    });

    debugLog(MODULE_NAME, '=== END RELEVANCE SETUP DEBUGGING ===\n');
}

function debugCurrentRelevanceState() {
    debugLog(MODULE_NAME, '\n📊 === CURRENT RELEVANCE STATE ===');

    const fieldsWithConditions = document.querySelectorAll('[data-relevance-condition]');
    fieldsWithConditions.forEach((field, index) => {
        const fieldId = field.getAttribute('data-item-id');
        const isVisible = field.style.display !== 'none' && !field.classList.contains('hidden');
        debugLog(MODULE_NAME, `Field ${fieldId}: ${isVisible ? '👁️ VISIBLE' : '🙈 HIDDEN'}`);
    });

    debugLog(MODULE_NAME, '=== END CURRENT STATE ===\n');
}

function setupFieldListeners() {
    debugLog(MODULE_NAME, '\n=== SETTING UP FIELD LISTENERS ===');

    try {
        // Get all fields that have conditions
        const allRelevantFields = document.querySelectorAll('[data-relevance-condition], [data-validation-condition]');
        debugLog(MODULE_NAME, `Found ${allRelevantFields.length} fields with conditions`);

        // For each field that has conditions
        allRelevantFields.forEach(field => {
            // Get the field ID
            const fieldId = field.getAttribute('data-item-id');
            if (!fieldId) return;

            // Get relevance condition
            const relevanceCondition = field.getAttribute('data-relevance-condition');
            if (relevanceCondition) {
                try {
                    const conditionData = JSON.parse(relevanceCondition);
                    debugLog(MODULE_NAME, `Setting up listeners for field ${fieldId} with relevance condition:`, conditionData);

                    // For each condition, add listeners to the referenced fields
                    // Use defensive condition access
                    const conditions = conditionData.conditions || conditionData['conditions'];
                    if (conditions && Array.isArray(conditions)) {
                        conditions.forEach(condition => {
                            if (condition.item_id) {
                                setupListenerForField(condition.item_id, fieldId);
                            }
                        });
                    }
                } catch (e) {
                    debugWarn(MODULE_NAME, `Failed to parse relevance condition for field ${fieldId}:`, e);
                }
            }
        });

        debugLog(MODULE_NAME, 'Field listeners setup complete');

        // Add a global fallback listener to catch any missed field changes
        setupGlobalFieldListener();

    } catch (error) {
        debugWarn(MODULE_NAME, 'Error setting up field listeners:', error);
    }
}

function setupGlobalFieldListener() {
    debugLog(MODULE_NAME, '\n🌐 Setting up global field change listener as fallback...');

    // Listen to all form changes at the document level (both input and change events)
    const handleGlobalFieldChange = (event) => {
        const element = event.target;

        // Only process form elements
        if (!['INPUT', 'SELECT', 'TEXTAREA'].includes(element.tagName)) {
            return;
        }

        // Check if this element change should trigger relevance checks
        const elementName = element.name || element.id;
        if (!elementName) return;

        // Extract field ID from name attribute (e.g., "field_value[39]" -> "39")
        let fieldId = null;
        const nameMatch = elementName.match(/field_value\[(\d+)\]/);
        if (nameMatch) {
            fieldId = nameMatch[1];
        } else if (element.id) {
            // Try to extract from ID (e.g., "field-39" -> "39")
            const idMatch = element.id.match(/^field-(\d+)$/);
            if (idMatch) {
                fieldId = idMatch[1];
            }
        }
        if (!fieldId) {
            const block = element.closest('.form-item-block[data-item-id]');
            if (block) fieldId = block.getAttribute('data-item-id');
        }

        if (!fieldId) return;

        debugLog(MODULE_NAME, `\n🌐 Global listener: Field ${fieldId} changed (event: ${event.type})`);
        debugLog(MODULE_NAME, `  📊 Element: ${element.tagName} name="${element.name}" id="${element.id}"`);
        debugLog(MODULE_NAME, `  📊 Current value: "${element.value}"`);

        // Layout clones fields and drops the per-input listeners that would
        // have asked for a full recheck. This document listener survives that
        // clone, so a typed answer still re-evaluates section groups.
        requestRelevanceRecheck(`global-field:${fieldId}`);

        // Find all fields that might be affected by this change
        const fieldsWithConditions = document.querySelectorAll('[data-relevance-condition]');
        fieldsWithConditions.forEach(field => {
            const condition = field.getAttribute('data-relevance-condition');
            try {
                const conditionData = JSON.parse(condition);
                // Use defensive condition access
                const conditions = conditionData.conditions || conditionData['conditions'];
                if (conditions && Array.isArray(conditions)) {
                    conditions.forEach(cond => {
                        // Check if this condition references the changed field
                        const conditionFieldId = String(cond.item_id || '').replace(/^indicator_/, '');
                        const normalizedChangedId = String(fieldId);

                        if (conditionFieldId === normalizedChangedId) {
                            const targetFieldId = field.getAttribute('data-item-id');
                            debugLog(MODULE_NAME, `  🎯 Field ${targetFieldId} depends on ${fieldId}, checking relevance...`);
                            // Use a small delay to ensure the value has been updated
                            setTimeout(() => {
                                checkFieldRelevance(targetFieldId);
                            }, 0);
                        }
                    });
                }
            } catch (e) {
                // Skip invalid conditions
            }
        });
    };

    // Listen to both input and change events
    document.addEventListener('input', handleGlobalFieldChange, true);
    document.addEventListener('change', handleGlobalFieldChange, true);

    debugLog(MODULE_NAME, '✅ Global field listener setup complete');
}

function setupListenerForField(sourceFieldId, targetFieldId) {
    debugLog(MODULE_NAME, `\n🔗 Setting up listener: field ${sourceFieldId} -> field ${targetFieldId}`);

    // Check if this is a plugin field - plugin fields use custom events, not traditional input listeners
    if (parsePluginMeasureId(sourceFieldId)) {
        debugLog(MODULE_NAME, `  🔌 Plugin field detected: ${sourceFieldId} - using custom event system`);
        debugLog(MODULE_NAME, `  📊 Added 0 listeners for field ${sourceFieldId} (plugin field uses custom events)`);
        return; // Skip setting up traditional input listeners for plugin fields
    }

    // Metadata tokens do not have DOM inputs and do not change at runtime; skip wiring listeners.
    try {
        const raw = String(sourceFieldId || '');
        const metaKey = raw.startsWith('metadata:') ? raw.slice('metadata:'.length)
            : raw.startsWith('metadata_') ? raw.slice('metadata_'.length)
            : raw;
        if (window.metadataContext && typeof window.metadataContext === 'object' && Object.prototype.hasOwnProperty.call(window.metadataContext, metaKey)) {
            debugLog(MODULE_NAME, `  🧩 Metadata token detected (${raw}); no listeners needed.`);
            return;
        }
    } catch (_e) {
        // no-op
    }

    // Normalize field ID - strip "indicator_" prefix if present for consistent lookup
    const normalizedSourceFieldId = sourceFieldId.toString().replace(/^indicator_/, '');

    // Find all possible input elements for the source field (try both original and normalized)
    const selectors = [
        `#field-${sourceFieldId}`,
        `#field-${normalizedSourceFieldId}`,
        `input[name*="indicator_${sourceFieldId}"]`,
        `input[name*="indicator_${normalizedSourceFieldId}"]`,
        `input[name*="dynamic_"][name*="${sourceFieldId}"]`,
        `input[name*="dynamic_"][name*="${normalizedSourceFieldId}"]`,
        `input[name="field_value[${sourceFieldId}]"]`,
        `input[name="field_value[${normalizedSourceFieldId}]"]`,
        `select[name="field_value[${sourceFieldId}]"]`,
        `select[name="field_value[${normalizedSourceFieldId}]"]`,
        `textarea[name="field_value[${sourceFieldId}]"]`,
        `textarea[name="field_value[${normalizedSourceFieldId}]"]`
    ];

    let listenersAdded = 0;
    selectors.forEach(selector => {
        const elements = document.querySelectorAll(selector);
        elements.forEach(element => {
            debugLog(MODULE_NAME, `  ✅ Adding listener to ${element.tagName} with name="${element.name}" id="${element.id}"`);
            listenersAdded++;

            // Create a unified handler function
            const handleFieldChange = (eventType, event) => {
                debugLog(MODULE_NAME, `\n🔄 FIELD ${eventType.toUpperCase()}: ${sourceFieldId}`);
                debugLog(MODULE_NAME, `  📊 Element: ${element.tagName} name="${element.name}" id="${element.id}"`);
                debugLog(MODULE_NAME, `  📊 Current value: "${element.value}"`);
                debugLog(MODULE_NAME, `  🎯 Triggering relevance check for field ${targetFieldId}`);

                // Use a small delay to ensure the value has been updated in the DOM
                // This is especially important for select elements that might be updated programmatically
                setTimeout(() => {
                    checkFieldRelevance(targetFieldId);
                }, 0);
            };

            // Add appropriate event listeners based on element type
            // Use capture phase and ensure events bubble properly
            const listenerOptions = { capture: false, passive: true };

            if (element.type === 'checkbox' || element.type === 'radio') {
                element.addEventListener('change', (e) => handleFieldChange('change', e), listenerOptions);
            } else if (element.tagName === 'SELECT') {
                // For SELECT elements, listen to change event
                element.addEventListener('change', (e) => handleFieldChange('change', e), listenerOptions);
                // Also listen to input event as a fallback (some libraries trigger input instead of change)
                element.addEventListener('input', (e) => handleFieldChange('input', e), listenerOptions);
            } else if (element.tagName === 'INPUT') {
                // For input fields, listen to both input (real-time) and change events
                element.addEventListener('input', (e) => handleFieldChange('input', e), listenerOptions);
                element.addEventListener('change', (e) => handleFieldChange('change', e), listenerOptions);
            } else if (element.tagName === 'TEXTAREA') {
                element.addEventListener('input', (e) => handleFieldChange('input', e), listenerOptions);
                element.addEventListener('change', (e) => handleFieldChange('change', e), listenerOptions);
            } else {
                // Fallback for other element types
                element.addEventListener('change', (e) => handleFieldChange('change', e), listenerOptions);
            }
        });
    });

    debugLog(MODULE_NAME, `  📊 Added ${listenersAdded} listeners for field ${sourceFieldId}`);

    if (listenersAdded === 0) {
        debugWarn(MODULE_NAME, `⚠️ WARNING: No elements found for field ${sourceFieldId} - listeners not added!`);
        debugLog(MODULE_NAME, `  🔍 Searched for selectors:`, selectors);
    }
}

export function checkAllRelevanceConditions(meta = {}) {
    // Debounce/re-entrancy guard: if we're already scanning, mark pending and exit.
    if (__isCheckingAll) {
        __pendingCheckAll = true;
        return;
    }

    __isCheckingAll = true;
    // A run was requested; clear the pending flag for this pass.
    __pendingCheckAll = false;
    __checkAllPasses += 1;
    beginPassCache();

    debugLog(MODULE_NAME, '\n🔍 === CHECKING ALL RELEVANCE CONDITIONS ===', meta);

    const elementsWithConditions = document.querySelectorAll('[data-relevance-condition]');
    debugLog(MODULE_NAME, `Checking ${elementsWithConditions.length} elements with relevance conditions`);

    try {
        elementsWithConditions.forEach(element => {
            // Section containers are identified by their ID pattern, regardless of data-item-id
            const sectionId = element.id && element.id.startsWith('section-container-') ? element.id.replace('section-container-', '') : null;
            const fieldId = !sectionId ? element.getAttribute('data-item-id') : null;

            // If this element depends on API-backed plugin variables/measures and they are not ready,
            // skip evaluation for now (prevents incorrect hides + value clears).
            // We'll run again once initConditions' readiness promise resolves or when plugin events fire.
            if (!__pluginDepsReady && elementDependsOnPlugin(element)) {
                if (!__afterPluginReadyRecheckScheduled) {
                    __afterPluginReadyRecheckScheduled = true;
                    try {
                        const p = window.__ifrcConditionsReady;
                        if (p && typeof p.then === 'function') {
                            p.then(() => {
                                __pluginDepsReady = true;
                                __afterPluginReadyRecheckScheduled = false;
                                requestRelevanceRecheck('after-plugin-ready');
                            }).catch(() => {
                                __afterPluginReadyRecheckScheduled = false;
                            });
                        } else {
                            // No promise available; fall back to a short delay.
                            setTimeout(() => {
                                __afterPluginReadyRecheckScheduled = false;
                                requestRelevanceRecheck('after-plugin-ready:fallback');
                            }, 500);
                        }
                    } catch (_e) {
                        __afterPluginReadyRecheckScheduled = false;
                    }
                }
                return;
            }

            if (sectionId) {
                checkSectionRelevance(sectionId);
            } else if (fieldId) {
                applyFieldRelevance(element);
            }
        });
    } finally {
        endPassCache();
    }

    debugLog(MODULE_NAME, '=== RELEVANCE CHECK COMPLETE ===\n');

    __isCheckingAll = false;

    // If anything requested another pass while we were running (e.g. values cleared),
    // run again to settle, but cap passes to avoid infinite oscillation.
    if (__pendingCheckAll) {
        if (__checkAllPasses < __MAX_CHECK_ALL_PASSES) {
            requestRelevanceRecheck(meta?.reason ? `${meta.reason}:pending` : 'pending');
        } else {
            debugWarn(MODULE_NAME, `⚠️ Relevance checks exceeded ${__MAX_CHECK_ALL_PASSES} passes; stopping further automatic rechecks to prevent a loop.`);
            __pendingCheckAll = false;
        }
    } else {
        // Reset pass counter when stable
        __checkAllPasses = 0;
        try {
            document.dispatchEvent(new CustomEvent('ifrc:relevance-settled'));
        } catch (_) { /* no-op */ }
    }
}

function sectionIdFromContainer(element) {
    if (!element || !element.id || !element.id.startsWith('section-container-')) return null;
    return element.id.slice('section-container-'.length);
}

function checkFieldRelevance(fieldId) {
    const fields = document.querySelectorAll(`[data-item-id="${fieldId}"]`);
    if (!fields.length) {
        debugWarn(MODULE_NAME, `❌ Field ${fieldId} not found in DOM`);
        return;
    }
    fields.forEach((field) => {
        // A subsection carries data-item-id equal to its section id. Layout
        // clones drop per-input listeners, so a typed answer reaches this
        // field check. Treat the container as a section so its display:none
        // is cleared; field hiding would leave the group invisible.
        const sectionId = sectionIdFromContainer(field);
        if (sectionId) {
            checkSectionRelevance(sectionId);
            return;
        }
        applyFieldRelevance(field);
    });
}

function applyFieldRelevance(field) {
    if (!field) return;
    const fieldId = field.getAttribute('data-item-id');
    const relevanceCondition = field.getAttribute('data-relevance-condition');
    if (!relevanceCondition) {
        debugLog(MODULE_NAME, `Field ${fieldId} has no relevance condition`);
        return;
    }

    try {
        const conditionData = JSON.parse(relevanceCondition);
        debugLog(MODULE_NAME, `\n🔍 Evaluating relevance for field ${fieldId}:`);
        debugLog(MODULE_NAME, `📝 Condition:`, conditionData);

        // Special debugging for plugin measures
        if (conditionData.conditions) {
            conditionData.conditions.forEach((condition, index) => {
                if (parsePluginMeasureId(condition.item_id)) {
                    debugLog(MODULE_NAME, `🔌 PLUGIN MEASURE CONDITION ${index + 1}: ${condition.item_id} ${condition.condition_type} "${condition.value}"`);
                }
            });
        }

        const shouldShow = evaluateConditions(conditionData, field);
        debugLog(MODULE_NAME, `🎯 Evaluation result: ${shouldShow ? 'SHOW' : 'HIDE'}`);

        const alreadyHidden = field.classList.contains('relevance-hidden');
        const alreadyVisible = field.classList.contains('relevance-visible');

        // Apply visibility with smooth transition
        if (shouldShow) {
            if (alreadyVisible && !alreadyHidden) {
                setWrapperVisibility(field, true);
            } else {
                field.classList.add('relevance-visible');
                field.classList.remove('relevance-hidden');

                // Load saved field values when showing
                loadSavedFieldValues(field);
                debugLog(MODULE_NAME, `✅ Field ${fieldId} is now VISIBLE and saved values loaded`);
                setWrapperVisibility(field, true);
            }
        } else if (alreadyHidden) {
            // Already hidden: keep values as they are (initial load preserves
            // server data; a later hide already cleared them).
            setWrapperVisibility(field, false);
        } else {
            field.classList.add('relevance-hidden');
            field.classList.remove('relevance-visible');

            // CRITICAL: Clear field values when hiding to prevent submitting invisible data
            clearFieldValues(field);
            debugLog(MODULE_NAME, `❌ Field ${fieldId} is now HIDDEN and values cleared`);
            setWrapperVisibility(field, false);
        }

        // Mark as processed for smooth transition
        field.classList.add('relevance-processed');

    } catch (error) {
        debugWarn(MODULE_NAME, `Error evaluating relevance for field ${fieldId}:`, error);
    }
}

function checkSectionRelevance(sectionId) {
    const section = document.querySelector(`#section-container-${sectionId}`);
    if (!section) {
        debugWarn(MODULE_NAME, `❌ Section ${sectionId} not found in DOM`);
        return;
    }

    const relevanceCondition = section.getAttribute('data-relevance-condition');
    if (!relevanceCondition) {
        debugLog(MODULE_NAME, `Section ${sectionId} has no relevance condition`);
        return;
    }

    try {
        const conditionData = JSON.parse(relevanceCondition);
        debugLog(MODULE_NAME, `\n🏗️ Evaluating relevance for section ${sectionId}:`);
        debugLog(MODULE_NAME, `📝 Condition:`, conditionData);

        const shouldShow = evaluateConditions(conditionData);
        debugLog(MODULE_NAME, `🎯 Evaluation result: ${shouldShow ? 'SHOW' : 'HIDE'}`);

        const alreadyHidden = section.classList.contains('relevance-hidden');
        const alreadyVisible = section.classList.contains('relevance-visible');

        // Apply visibility to entire section
        if (shouldShow) {
            section.classList.add('relevance-visible');
            section.classList.remove('relevance-hidden');
            // IMPORTANT: In paginated templates, pagination.js owns page visibility.
            // Do NOT force-show a section that belongs to a different page.
            const sectionsContainer = document.getElementById('sections-container');
            const isPaginated = sectionsContainer?.dataset?.isPaginated === 'true';
            const currentPageNum =
                (isPaginated && window.__ifrcPagination && typeof window.__ifrcPagination.getCurrentPageNumber === 'function')
                    ? window.__ifrcPagination.getCurrentPageNumber()
                    : null;
            const sectionPageNum = parseInt(section.dataset.pageNumber || '1', 10);

            if (isPaginated && Number.isFinite(sectionPageNum) && Number.isFinite(currentPageNum) && sectionPageNum !== currentPageNum) {
                // IMPORTANT: pagination.js owns page visibility; also enforce via !important
                // because relevance-visible CSS may use display:* !important.
                section.style.setProperty('display', 'none', 'important');
                debugLog(
                    MODULE_NAME,
                    `✅ Section ${sectionId} is relevant but not on active page; keeping hidden (pagination).`,
                    { sectionPageNum, currentPageNum }
                );
            } else {
                // Remove any prior forced hiding (including !important) before showing.
                section.style.removeProperty('display');
                debugLog(MODULE_NAME, `✅ Section ${sectionId} is now VISIBLE`);
            }

            // Also update navigation link if present
            if (!alreadyVisible) {
                updateSectionNavigation(sectionId, true);
            }

            // Ask pagination to re-apply visibility (respects relevance-hidden + active page)
            if (isPaginated && window.__ifrcPagination && typeof window.__ifrcPagination.refresh === 'function') {
                window.__ifrcPagination.refresh({ reason: 'conditions:section-show', sectionId });
            }
        } else {
            // Only clear section values when the section was previously visible and we are now hiding it.
            // Do NOT clear when the section was already hidden (e.g. on initial load): server-rendered
            // values (e.g. dynamic indicator data) must be preserved so they appear when the user
            // later satisfies the condition and the section becomes visible.
            if (!alreadyHidden) {
                clearSectionValues(section);
                debugLog(MODULE_NAME, `❌ Section ${sectionId} is now HIDDEN and values cleared`);
            } else {
                debugLog(MODULE_NAME, `❌ Section ${sectionId} remains HIDDEN (values preserved for when condition is met)`);
            }

            section.classList.add('relevance-hidden');
            section.classList.remove('relevance-visible');
            // Enforce hidden even if other CSS tries to show it.
            section.style.setProperty('display', 'none', 'important');

            if (!alreadyHidden) {
                updateSectionNavigation(sectionId, false);

                // Ask pagination to re-apply visibility (prevents later page changes from re-showing relevance-hidden)
                const sectionsContainer = document.getElementById('sections-container');
                const isPaginated = sectionsContainer?.dataset?.isPaginated === 'true';
                if (isPaginated && window.__ifrcPagination && typeof window.__ifrcPagination.refresh === 'function') {
                    window.__ifrcPagination.refresh({ reason: 'conditions:section-hide', sectionId });
                }
            }
        }

        // Mark as processed for smooth transition
        section.classList.add('relevance-processed');

    } catch (error) {
        debugWarn(MODULE_NAME, `Error evaluating relevance for section ${sectionId}:`, error);
    }
}

function clearSectionValues(section) {
    // Bulk clear without firing per-input events (those can cascade into re-entrant relevance scans).
    // We'll request a single debounced recheck after the batch, and only if a value actually changed.
    let changed = false;
    withBulkClearSuppressed(() => {
        const inputs = section.querySelectorAll('input, select, textarea');
        inputs.forEach(input => {
            if (input.type === 'checkbox' || input.type === 'radio') {
                if (input.checked) {
                    input.checked = false;
                    changed = true;
                }
            } else if (input.value !== '') {
                input.value = '';
                changed = true;
            }
        });
        debugLog(MODULE_NAME, `🧹 Cleared ${inputs.length} field values in hidden section (batched)`);
    });

    if (changed) {
        invalidateFieldValueCache();
        requestRelevanceRecheck('conditions:clearSectionValues');
    }
}

function updateSectionNavigation(sectionId, isVisible) {
    debugLog(MODULE_NAME, `🧭 updateSectionNavigation called: section ${sectionId}, visible: ${isVisible}`);

    // Update navigation sidebar link if it exists
    const selector = `[data-section-id="section-container-${sectionId}"]`;
    const navLink = document.querySelector(selector);
    debugLog(MODULE_NAME, `🧭 Selector: ${selector}, Found:`, navLink ? 'YES' : 'NO');
    if (navLink) {
        const parentLi = navLink.closest('li');

        if (isVisible) {
            // Show the navigation item
            if (parentLi) {
                parentLi.style.display = '';
                parentLi.classList.remove('hidden');
            }
            navLink.style.display = '';
            navLink.classList.remove('hidden');

            // If this is a sub-section, ensure its parent section nav is also visible
            const parentUl = parentLi?.parentElement;
            if (parentUl && parentUl.classList.contains('ml-6')) {
                // This is a sub-section nav, ensure parent li is visible
                const parentSectionLi = parentUl.closest('li');
                if (parentSectionLi) {
                    parentSectionLi.style.display = '';
                    parentSectionLi.classList.remove('hidden');
                }
            }
        } else {
            // Hide the navigation item
            if (parentLi) {
                parentLi.style.display = 'none';
                parentLi.classList.add('hidden');
            }
            navLink.style.display = 'none';
            navLink.classList.add('hidden');

            // Check if this was the last visible sub-section, and if so, hide the parent section nav too
            const parentUl = parentLi?.parentElement;
            if (parentUl && parentUl.classList.contains('ml-6')) {
                // This is a sub-section nav - check if all siblings are hidden
                const siblingLinks = Array.from(parentUl.querySelectorAll('a[data-section-id]'));
                const allSiblingsHidden = siblingLinks.every(link =>
                    link.style.display === 'none' || link.classList.contains('hidden')
                );

                if (allSiblingsHidden) {
                    // Hide the entire sub-section list and check parent section
                    parentUl.style.display = 'none';
                    const parentSectionLi = parentUl.closest('li');
                    const parentSectionLink = parentSectionLi?.querySelector('a[data-section-id]');

                    // If parent section itself is also hidden, hide the whole parent li
                    if (parentSectionLink && (parentSectionLink.style.display === 'none' || parentSectionLink.classList.contains('hidden'))) {
                        if (parentSectionLi) {
                            parentSectionLi.style.display = 'none';
                        }
                    }
                } else {
                    // Some sub-sections are still visible, make sure parent ul is visible
                    parentUl.style.display = '';
                }
            }
        }

        debugLog(MODULE_NAME, `🧭 Updated navigation for section ${sectionId}: ${isVisible ? 'visible' : 'hidden'}`);
    } else {
        debugLog(MODULE_NAME, `🧭 Navigation element not found for section ${sectionId}`);
    }
}

export function evaluateConditions(conditionData, scopeElement) {
    debugLog(MODULE_NAME, `🔍 evaluateConditions called with:`, conditionData);
    debugLog(MODULE_NAME, `   Type: ${typeof conditionData}`);

    const parsedData = parseConditionPayloadMaybe(conditionData);
    if (!parsedData) {
        debugLog(MODULE_NAME, '❌ Condition payload could not be normalized; defaulting to visible');
        return true;
    }

    debugLog(MODULE_NAME, `   parsedData:`, parsedData);
    debugLog(MODULE_NAME, `   parsedData.conditions:`, parsedData?.conditions);
    debugLog(MODULE_NAME, `   Is array?:`, Array.isArray(parsedData?.conditions));

    const conditions = parsedData?.conditions;

    if (!parsedData || !conditions || !Array.isArray(conditions)) {
        debugLog(MODULE_NAME, 'No valid conditions to evaluate, defaulting to visible');
        debugLog(MODULE_NAME, `   parsedData exists: ${!!parsedData}`);
        debugLog(MODULE_NAME, `   conditions exists: ${!!conditions}`);
        debugLog(MODULE_NAME, `   conditions is array: ${Array.isArray(conditions)}`);
        return true;
    }

    debugLog(MODULE_NAME, `📊 Evaluating ${conditions.length} conditions with logic: ${parsedData.logic}`);

    const results = conditions.map((condition, index) => {
        debugLog(MODULE_NAME, `  🔍 Evaluating condition ${index + 1}: ${condition.condition_type} on ${condition.item_id} with value "${condition.value}"`);
        const result = evaluateSingleCondition(condition, scopeElement);
        debugLog(MODULE_NAME, `  ✅ Condition ${index + 1}: ${condition.condition_type} on ${condition.item_id} = ${result}`);
        return result;
    });

    // Apply logic (AND/OR)
    const finalResult = parsedData.logic === 'OR'
        ? results.some(result => result === true)
        : results.every(result => result === true);

    debugLog(MODULE_NAME, `  🎯 Logic: ${parsedData.logic}, Individual results: [${results.join(', ')}], Final result: ${finalResult}`);
    return finalResult;
}

function evaluateSingleCondition(condition, scopeElement) {
    const { condition_type, item_id, value: expectedValue, value_field_id } = condition;

    if (condition_type === SUM_CONDITION) return evaluateSumCondition(condition);

    // Handle plugin measures - extract the base field ID
    let fieldId = item_id;
    let isPluginMeasure = false;
    let measureName = '';

    // Convert numeric item_id to prefixed format if needed
    const _rawItemIdStr = (item_id === null || item_id === undefined) ? '' : String(item_id);
    const _isNumericItemId = (typeof item_id === 'number') || (typeof item_id === 'string' && /^\d+$/.test(_rawItemIdStr));
    // IMPORTANT: plugin field IDs are numeric too; if this numeric ID matches a plugin container,
    // do NOT convert to `question_<id>` etc. We want getCurrentFieldValue("<id>") to resolve
    // the plugin's data-* attributes (e.g. data-operations-count).
    if (_isNumericItemId && isPluginFieldId(_rawItemIdStr)) {
        fieldId = _rawItemIdStr;
        debugLog(MODULE_NAME, `    🔌 Numeric ID ${item_id} matches a plugin field; skipping prefix conversion.`);
    } else if (_isNumericItemId) {
        fieldId = resolveNumericFieldId(item_id);
        if (fieldId !== _rawItemIdStr) {
            debugLog(MODULE_NAME, `    🔄 Converted numeric ID ${item_id} to: ${fieldId}`);
        } else {
            debugLog(MODULE_NAME, `    🔄 Using bare numeric ID ${item_id} (entry-form data-item-id)`);
        }
    } else {
        const parsedMeasure = parsePluginMeasureId(item_id);
        if (parsedMeasure) {
            fieldId = item_id; // pass full id so plugin measure data attribute is resolved
            measureName = parsedMeasure.measureId;
            isPluginMeasure = true;
            debugLog(MODULE_NAME, `    🔌 PLUGIN MEASURE DETECTED: ${item_id}`);
            debugLog(MODULE_NAME, `    🔌 Base field ID: ${parsedMeasure.baseFieldId}, Measure: ${measureName}`);
        }
    }

    // Get the actual value from the field (prefer current DOM over existingData).
    // If item_id is a variable token like "[SOME_VAR]" or "var:SOME_VAR", treat it as a plugin variable.
    const varKey = normalizeVariableToken(item_id);
    const actualValue = varKey ? getPluginVariable(varKey) : readConditionFieldValue(fieldId, scopeElement, condition_type);
    debugLog(MODULE_NAME, `    📊 Getting value for ${item_id} (fieldId: ${fieldId}): "${actualValue}" (type: ${typeof actualValue})`);

    // Debug plugin fields only when there are issues
    if (isPluginMeasure && actualValue === null) {
        debugLog(MODULE_NAME, `    🔌 Plugin field issue: ${item_id} -> fieldId: ${fieldId}, value: "${actualValue}"`);
    }

    // Resolve expected value: either from field reference or static value
    let resolvedExpectedValue = expectedValue;
    if (value_field_id !== null && value_field_id !== undefined) {
        const refFieldId = resolveNumericFieldId(value_field_id);
        resolvedExpectedValue = readCurrentFieldValue(refFieldId);
        debugLog(MODULE_NAME, `    🔗 Field reference: using value from field ${refFieldId} (ID: ${value_field_id}) = "${resolvedExpectedValue}"`);
    }

    // Support plugin variables like [SOME_VAR] in relevance condition "value" fields
    resolvedExpectedValue = resolveVariablePlaceholders(resolvedExpectedValue);

    const result = compareCondition(condition_type, actualValue, resolvedExpectedValue);
    if (result === undefined) {
        debugWarn(MODULE_NAME, `Unknown condition type: ${condition_type}`);
        return false;
    }
    debugLog(MODULE_NAME, `    ✅ ${condition_type} -> ${result} (value: "${actualValue}", expected: "${resolvedExpectedValue}")`);
    return result;
}

function clearFieldValues(fieldContainer) {
    if (!fieldContainer) {
        debugWarn(MODULE_NAME, window.t('No field container provided to clearFieldValues'));
        return;
    }

    debugLog(MODULE_NAME, `🧹 Clearing values in field container:`, fieldContainer);

    // Find all input, select, and textarea elements within this field
    const inputs = fieldContainer.querySelectorAll('input, select, textarea');
    debugLog(MODULE_NAME, `  Found ${inputs.length} inputs to clear`);
    let changed = false;

    // Also find and clear any hidden inputs associated with this field ID
    const fieldId = fieldContainer.getAttribute('data-item-id');
    let hiddenInputsToClear = [];
    if (fieldId) {
        // Look for hidden inputs with names that match this field
        hiddenInputsToClear = allHiddenInputs().filter(input => {
            return input.name && (
                input.name.includes(`field_value[${fieldId}]`) ||
                input.name.includes(`field_${fieldId}_`) ||
                input.name.includes(`edit_document_id[${fieldId}]`) ||
                input.name.includes(`edit_document_language[${fieldId}]`) ||
                input.name.includes(`edit_document_file[${fieldId}]`) ||
                input.name.includes(`field_language[${fieldId}]`)
            );
        });
    }

    debugLog(MODULE_NAME, `  Found ${hiddenInputsToClear.length} hidden inputs to clear for field ${fieldId}`);

    withBulkClearSuppressed(() => inputs.forEach((input, index) => {
        const oldValue = input.value;
        const inputName = input.name || input.id || `input-${index}`;

        // Skip data availability checkboxes - we don't want to clear those
        if (input.name && (input.name.includes('_data_not_available') || input.name.includes('_not_applicable'))) {
            debugLog(MODULE_NAME, `  🔒 Skipping data availability checkbox: ${inputName}`);
            return;
        }

        switch (input.type) {
            case 'checkbox':
            case 'radio':
                if (input.checked) {
                    input.checked = false;
                    changed = true;
                    debugLog(MODULE_NAME, `  ✅ Unchecked ${input.type}: ${inputName} (was checked)`);
                }
                break;
            case 'select-one':
            case 'select-multiple':
                if (input.selectedIndex !== 0) {
                    input.selectedIndex = 0; // Reset to first option (usually empty/default)
                    changed = true;
                    debugLog(MODULE_NAME, `  📋 Reset select: ${inputName} (was "${oldValue}")`);
                }
                break;
            default:
                // Text, number, textarea, etc.
                if (input.value !== '') {
                    input.value = '';
                    changed = true;
                    debugLog(MODULE_NAME, `  🧹 Cleared ${input.type || 'input'}: ${inputName} (was "${oldValue}")`);

                    // Clear any formatted number displays
                    const container = input.closest('.number-input-container');
                    if (container) {
                        const formattedDisplay = container.querySelector('.formatted-number');
                        if (formattedDisplay) {
                            formattedDisplay.textContent = '';
                            formattedDisplay.style.display = 'none';
                            debugLog(MODULE_NAME, `  🧹 Cleared formatted display for: ${inputName}`);
                        }
                    }

                }
                break;
        }
    }));

    // Clear hidden inputs associated with this field
    withBulkClearSuppressed(() => hiddenInputsToClear.forEach((hiddenInput, index) => {
        const oldValue = hiddenInput.value;
        const inputName = hiddenInput.name || `hidden-input-${index}`;

        if (oldValue !== '') {
            hiddenInput.value = '';
            changed = true;
            debugLog(MODULE_NAME, `  🧹 Cleared hidden input: ${inputName} (was "${oldValue}")`);
        }
    }));

    debugLog(MODULE_NAME, `🧹 Field clearing complete for container`);

    // Request one debounced relevance pass to settle dependent fields.
    if (changed) {
        invalidateFieldValueCache();
        requestRelevanceRecheck('conditions:clearFieldValues');
    }
}

function loadSavedFieldValues(fieldContainer) {
    if (!fieldContainer) {
        debugWarn(MODULE_NAME, window.t('No field container provided to loadSavedFieldValues'));
        return;
    }

    // Get the field ID from the container
    const fieldId = fieldContainer.getAttribute('data-item-id');
    if (!fieldId) {
        debugLog(MODULE_NAME, `  ℹ️ No field ID found for field container`);
        return;
    }

    // Check if we have existing data
    if (!window.existingData) {
        debugLog(MODULE_NAME, `  ℹ️ No existing data available`);
        return;
    }

    const dataKey = `field_value[${fieldId}]`;
    const savedValue = window.existingData[dataKey];

    if (savedValue === null || savedValue === undefined || savedValue === '') {
        debugLog(MODULE_NAME, `  ℹ️ No saved value found for field ${fieldId} (key: ${dataKey})`);
        return;
    }

    debugLog(MODULE_NAME, `🔄 Loading saved values for field ${fieldId}:`, savedValue);

    // Find all input, select, and textarea elements within this field
    const inputs = fieldContainer.querySelectorAll('input, select, textarea');

    inputs.forEach((input, index) => {
        const inputName = input.name || input.id || `input-${index}`;

        // Skip data availability checkboxes - we don't want to load saved values for those
        if (input.name && (input.name.includes('_data_not_available') || input.name.includes('_not_applicable'))) {
            debugLog(MODULE_NAME, `  🔒 Skipping data availability checkbox: ${inputName}`);
            return;
        }

        // Only load values for the main field input (not data availability checkboxes)
        if (!input.name || !input.name.includes(`field_value[${fieldId}]`)) {
            return;
        }

        // Load the saved value based on input type
        switch (input.type) {
            case 'checkbox':
                // For checkboxes, check if the saved value matches the checkbox value
                if (input.value === savedValue || (input.value === '1' && savedValue === true) || (input.value === '1' && savedValue === '1')) {
                    input.checked = true;
                    debugLog(MODULE_NAME, `  ✅ Loaded checkbox: ${inputName} = "${savedValue}" (checked)`);
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                }
                break;
            case 'radio':
                // For radio buttons, check if the saved value matches the radio value
                if (input.value === savedValue) {
                    input.checked = true;
                    debugLog(MODULE_NAME, `  ✅ Loaded radio: ${inputName} = "${savedValue}" (checked)`);
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                }
                break;
            case 'select-one':
            case 'select-multiple':
                // For select dropdowns, find and select the option with the saved value
                const options = input.querySelectorAll('option');
                for (const option of options) {
                    if (option.value === savedValue.toString()) {
                        option.selected = true;
                        debugLog(MODULE_NAME, `  📋 Loaded select: ${inputName} = "${savedValue}"`);
                        input.dispatchEvent(new Event('change', { bubbles: true }));
                        break;
                    }
                }
                break;
            default:
                // Text, number, textarea, etc.
                input.value = savedValue.toString();
                debugLog(MODULE_NAME, `  🔄 Loaded ${input.type || 'input'}: ${inputName} = "${savedValue}"`);

                // Update any formatted number displays
                const container = input.closest('.number-input-container');
                if (container) {
                    const formattedDisplay = container.querySelector('.formatted-number');
                    if (formattedDisplay) {
                        // Try to format the number if it's a number input
                        if (input.type === 'number') {
                            const numValue = parseFloat(savedValue);
                            if (!isNaN(numValue)) {
                                formattedDisplay.textContent = numValue.toLocaleString();
                                formattedDisplay.style.display = 'block';
                            }
                        }
                    }
                }

                // Trigger change event to notify other systems
                input.dispatchEvent(new Event('input', { bubbles: true }));
                input.dispatchEvent(new Event('change', { bubbles: true }));
                break;
        }
    });

    invalidateFieldValueCache();
    debugLog(MODULE_NAME, `🔄 Field value loading complete for field ${fieldId}`);
}

// Make function globally available for debugging
window.checkAllRelevanceConditions = checkAllRelevanceConditions;
window.checkFieldRelevance = checkFieldRelevance;
window.clearFieldValues = clearFieldValues;
window.loadSavedFieldValues = loadSavedFieldValues;

/**
 * Collect all hidden field IDs and add them to the form for server processing
 */
function collectHiddenFieldsForSubmission() {
    // Collect hidden field IDs for server clearing/validation skipping.
    //
    // IMPORTANT:
    // - Field-level relevance adds `.relevance-hidden` directly on `.form-item-block[data-item-id]`
    // - Section-level relevance adds `.relevance-hidden` on the section container (e.g. `#section-container-...`)
    //   but does NOT add `.relevance-hidden` to each child field. We still must include those child field IDs
    //   so the backend does not enforce required fields that were not shown to the user.
    const hiddenFieldIds = new Set();

    // 1) Field-level relevance-hidden
    document.querySelectorAll('.relevance-hidden[data-item-id]').forEach(field => {
        const fieldId = field.getAttribute('data-item-id');
        if (fieldId) {
            hiddenFieldIds.add(fieldId);
            debugLog(MODULE_NAME, `📋 Collected hidden field for server clearing: ${fieldId}`);
        }
    });

    // 2) Section-level hiding: include all contained form item IDs.
    //
    // Sections can be hidden either by relevance (ideal: `.relevance-hidden`) or temporarily via inline
    // `display:none` during early initialization. We treat "hidden + relevance condition" as hidden-by-relevance,
    // but we must NOT include sections hidden only due to pagination (other pages).
    const getComputedHidden = (el) => {
        try {
            const cs = window.getComputedStyle(el);
            return cs.display === 'none' || cs.visibility === 'hidden';
        } catch (_) {
            return false;
        }
    };

    const currentPageNum =
        (window.__ifrcPagination && typeof window.__ifrcPagination.getCurrentPageNumber === 'function')
            ? window.__ifrcPagination.getCurrentPageNumber()
            : null;

    const hiddenSectionCandidates = document.querySelectorAll('div[id^="section-container-"][data-relevance-condition], div[id^="section-container-"].relevance-hidden');
    hiddenSectionCandidates.forEach(section => {
        const isHiddenByClassOrStyle =
            section.classList.contains('relevance-hidden') ||
            section.classList.contains('hidden') ||
            getComputedHidden(section) ||
            section.style.display === 'none';

        if (!isHiddenByClassOrStyle) return;

        // If pagination is active and this section is on a different page, do NOT treat it as hidden-by-relevance.
        if (Number.isFinite(currentPageNum)) {
            const sectionPageNum = parseInt(section.dataset.pageNumber || '1', 10);
            if (Number.isFinite(sectionPageNum) && sectionPageNum !== currentPageNum) {
                return;
            }
        }

        // Only include the section if it is tied to relevance (has a relevance condition) OR explicitly relevance-hidden.
        const hasRelevanceCondition = section.hasAttribute('data-relevance-condition') || section.classList.contains('relevance-hidden');
        if (!hasRelevanceCondition) return;

        section
            .querySelectorAll('.form-item-block[data-item-id]:not([data-item-type="blank"])')
            .forEach(field => {
                const fieldId = field.getAttribute('data-item-id');
                if (fieldId) hiddenFieldIds.add(fieldId);
            });
    });

    const hiddenFieldIdList = Array.from(hiddenFieldIds);

    // Always ensure the hidden input exists and reflects current state (avoid stale values).
    let hiddenFieldsInput = document.getElementById('hidden_fields_to_clear');
    if (!hiddenFieldsInput) {
        hiddenFieldsInput = document.createElement('input');
        hiddenFieldsInput.type = 'hidden';
        hiddenFieldsInput.name = 'hidden_fields_to_clear';
        hiddenFieldsInput.id = 'hidden_fields_to_clear';
        const form = document.getElementById('focalDataEntryForm');
        if (form) {
            form.appendChild(hiddenFieldsInput);
        }
    }
    if (hiddenFieldsInput) {
        hiddenFieldsInput.value = hiddenFieldIdList.join(',');
    }

    if (hiddenFieldIdList.length > 0) {
        debugLog(MODULE_NAME, `📋 Added ${hiddenFieldIdList.length} hidden field IDs to form submission: ${hiddenFieldIdList.join(', ')}`);
    }
}

// Make the function globally available
window.collectHiddenFieldsForSubmission = collectHiddenFieldsForSubmission;

// Debug utility to check a specific field value
window.debugFieldValue = function(fieldId) {
    debugLog(MODULE_NAME, `=== DEBUG FIELD ${fieldId} ===`);
    const value = getCurrentFieldValue(fieldId);
    debugLog(MODULE_NAME, `getCurrentFieldValue(${fieldId}):`, value);

    // Check all possible checkbox patterns
    const patterns = [
        `indicator_${fieldId}_standard_value`,
        `field_value[${fieldId}]`,
        `dynamic_*_${fieldId}_standard_value`
    ];

    patterns.forEach(pattern => {
        const checkboxes = document.querySelectorAll(`input[name="${pattern}"], input[name*="${fieldId}"][name*="standard_value"]`);
        if (checkboxes.length > 0) {
            debugLog(MODULE_NAME, `Found ${checkboxes.length} checkboxes for pattern "${pattern}"`);
            checkboxes.forEach((cb, i) => {
                debugLog(MODULE_NAME, `  Checkbox ${i}: name="${cb.name}", value="${cb.value}", checked=${cb.checked}`);
            });
        } else {
            debugLog(MODULE_NAME, `No checkboxes found for pattern "${pattern}"`);
        }
    });

    // Check existing data
    if (window.existingData) {
        const dataKey = `field_value[${fieldId}]`;
        debugLog(MODULE_NAME, `existingData["${dataKey}"]:`, window.existingData[dataKey]);
    }

    debugLog(MODULE_NAME, `=== END DEBUG FIELD ${fieldId} ===`);
};
