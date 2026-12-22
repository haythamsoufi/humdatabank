/**
 * The `equals_sum_of` validation condition on the entry form. Matrices add numeric
 * cells that count toward the row total; repeated items add every entry.
 */

import { __deserializeMatrixData, __parseMatrixCellKey } from './matrix/formatting.js';

export const SUM_CONDITION = 'equals_sum_of';
const TOLERANCE = 0.02;

const _t = (key) => (typeof window.t === 'function' ? window.t(key) : key);

function numeric(value) {
    if (value === null || value === undefined || value === '') return 0;
    const n = Number(String(value).replace(/,/g, ''));
    return Number.isFinite(n) ? n : 0;
}

function matrixTotal(block) {
    const hidden = block.querySelector('input[type="hidden"][id^="matrix-data-"]')
        || block.querySelector('input[type="hidden"][name*="field_"]');
    const data = __deserializeMatrixData(hidden?.value || '') || {};
    let config = {};
    try {
        const container = block.querySelector('.matrix-container') || block;
        config = JSON.parse(container.getAttribute('data-matrix-config') || '{}') || {};
    } catch { /* ignore bad config */ }
    const skipped = new Set((config.columns || [])
        .filter((col) => col?.include_in_row_total === false)
        .map((col) => col.name));

    let total = 0;
    Object.entries(data).forEach(([key, raw]) => {
        if (/^(?:_|col_header\||col_header_go_unmatched\||row_go_unmatched\|)/.test(key) || key.endsWith('_Total')) return;
        const column = __parseMatrixCellKey(key, config)?.columnName;
        if (config.columns?.length && (!column || skipped.has(column))) return;
        total += numeric(raw && typeof raw === 'object' ? (raw.modified ?? raw.original ?? raw.value) : raw);
    });
    return total;
}

function blockTotal(block) {
    if (block.querySelector('input[name*="_data_not_available"]:checked, input[name*="_not_applicable"]:checked')) return 0;
    if (block.getAttribute('data-item-type') === 'matrix' || block.querySelector('.matrix-container')) {
        return matrixTotal(block);
    }
    const mode = block.querySelector('input[name$="_reporting_mode"]:checked')?.value;
    const group = mode && Array.from(block.querySelectorAll('.disaggregation-inputs[data-mode]'))
        .find((el) => el.dataset.mode === mode);
    if (group) {
        return Array.from(group.querySelectorAll('input[type="number"], input[data-numeric="true"]'))
            .reduce((sum, input) => sum + numeric(input.value), 0);
    }
    const input = block.querySelector('input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]), select, textarea');
    return numeric(input?.value);
}

function blocksFor(itemId) {
    return Array.from(document.querySelectorAll('.form-item-block[data-item-id]'))
        .filter((block) => block.dataset.itemId === String(itemId));
}

// Page and section validation mark out-of-scope sections `relevance-hidden`; their values still count.
const NOT_ANSWERED = '.repeat-template, .relevance-hidden:not([data-ifrc-page-validate-scope]):not([data-ifrc-section-validate-scope])';

function itemTotal(itemId) {
    return blocksFor(itemId)
        .filter((block) => !block.closest(NOT_ANSWERED))
        .reduce((sum, block) => sum + blockTotal(block), 0);
}

export function sumConditions(rule) {
    return (rule?.conditions || []).filter((condition) => condition?.condition_type === SUM_CONDITION);
}

function sumTotals(condition) {
    const sources = [...new Set((condition.value_item_ids || []).map(String))];
    return {
        total: itemTotal(condition.item_id),
        parts: sources.reduce((sum, id) => sum + itemTotal(id), 0),
    };
}

export function evaluateSumCondition(condition) {
    const { total, parts } = sumTotals(condition);
    return Math.abs(parts - total) <= TOLERANCE + 1e-12;
}

export function findBrokenSum(rule) {
    return sumConditions(rule).find((condition) => !evaluateSumCondition(condition));
}

export function sumMessage(condition, label) {
    const { total, parts } = sumTotals(condition);
    const values = { label, parts: Number(parts.toPrecision(12)), total: Number(total.toPrecision(12)) };
    return _t('%(label)s: the parts must add up to the total (parts %(parts)s, total %(total)s).')
        .replace(/%\((label|parts|total)\)s/g, (_, key) => values[key]);
}

export function referencedItemIds(rule) {
    return (rule?.conditions || [])
        .flatMap((c) => [c.item_id, c.value_field_id, ...(c.value_item_ids || [])])
        .filter((id) => id !== null && id !== undefined && id !== '')
        .map(String);
}

/** During page submit, a sum reaching into another page is left to the server. */
export function isSumOutOfPageScope(rule) {
    return sumConditions(rule).length > 0 && referencedItemIds(rule).some((id) => blocksFor(id)
        .some((block) => block.closest('[data-ifrc-page-validate-scope]')));
}
