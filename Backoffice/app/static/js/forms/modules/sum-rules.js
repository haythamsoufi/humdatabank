/**
 * Client check for generic sum rules. Draft saves skip form validation entirely.
 */

import { __deserializeMatrixData } from './matrix/formatting.js';

function numeric(value) {
    if (value === null || value === undefined || value === '') return 0;
    const n = Number(String(value).replace(/,/g, ''));
    return Number.isFinite(n) ? n : 0;
}

function skipColumns(container) {
    const skipped = new Set();
    try {
        const config = JSON.parse(container?.getAttribute('data-matrix-config') || '{}');
        (config.columns || []).forEach((col) => {
            if (col && col.include_in_row_total === false && col.name) skipped.add(String(col.name));
        });
    } catch (_e) { /* ignore bad config */ }
    return skipped;
}

function matrixTotal(block) {
    const hidden = block.querySelector('input[type="hidden"][id^="matrix-data-"]')
        || block.querySelector('input[type="hidden"][name*="field_"]');
    const data = __deserializeMatrixData(hidden?.value || '') || {};
    const skipped = skipColumns(block.querySelector('.matrix-container') || block);
    let total = 0;
    Object.entries(data).forEach(([key, raw]) => {
        if (!key || key.startsWith('_')) return;
        const col = key.includes('_') ? key.split('_').slice(1).join('_') : key;
        if (skipped.has(col)) return;
        const value = raw && typeof raw === 'object' ? (raw.value ?? raw.v) : raw;
        total += numeric(value);
    });
    return total;
}

function blockTotal(block) {
    if (!block) return 0;
    if (block.getAttribute('data-item-type') === 'matrix' || block.querySelector('.matrix-container')) {
        return matrixTotal(block);
    }
    const input = block.querySelector('input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]), select, textarea');
    return numeric(input?.value);
}

function itemTotal(itemId) {
    const repeated = Array.from(document.querySelectorAll(`.repeat-entry .form-item-block[data-item-id="${itemId}"]`));
    if (repeated.length) {
        return repeated.reduce((sum, block) => sum + blockTotal(block), 0);
    }
    return blockTotal(document.querySelector(`.form-item-block[data-item-id="${itemId}"]`));
}

function gateIsYes(gateId) {
    if (!gateId) return true;
    const block = document.querySelector(`.form-item-block[data-item-id="${gateId}"]`);
    if (!block) return true;
    const checked = block.querySelector('input[type="checkbox"]:checked, input[type="radio"]:checked');
    const value = (checked?.value || block.querySelector('select')?.value || '').toLowerCase();
    return value === 'yes' || value === 'true' || value === '1';
}

export function collectSumRuleErrors() {
    const errors = [];
    document.querySelectorAll('.form-item-block[data-sum-rule]').forEach((block) => {
        let rule = {};
        try { rule = JSON.parse(block.getAttribute('data-sum-rule') || '{}'); } catch (_e) { return; }
        const sources = Array.isArray(rule.source_item_ids) ? rule.source_item_ids : [];
        if (!sources.length) return;
        if (!gateIsYes(rule.gate_item_id)) return;
        const targetId = block.getAttribute('data-item-id');
        const target = itemTotal(targetId);
        const parts = sources.reduce((sum, id) => sum + itemTotal(id), 0);
        if (Math.abs(parts - target) > 0.02) {
            const label = block.querySelector('label')?.textContent?.trim() || 'This field';
            const field = block.querySelector('input[data-cell-key], input:not([type="hidden"]), select, textarea') || block;
            errors.push({
                field,
                container: block,
                message: `${label}: the parts must add up to the total (parts ${parts}, total ${target}).`,
                type: 'sum_rule',
            });
        }
    });
    return errors;
}
