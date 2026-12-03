/**
 * Free-text ("text") and dropdown ("select") matrix cells.
 *
 * Their values are stored as plain strings under the usual "rowId_columnName"
 * key. They never take part in totals or calculated columns and are never run
 * through the numeric formatter. Editable cells are <textarea> (grows with the text) or
 * <select>; on a read-only form they are a <span> with the same data-cell-key.
 */
import { _t } from './shared.js';
import { isMatrixTextColumnType } from './calculation.js';

export const MATRIX_TEXT_CELL_CLASS = 'matrix-text-cell';

const EDITABLE_CONTROL_CLASSES = 'w-full px-2 py-1 border-0 bg-transparent text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-blue-500';
const READONLY_CELL_CLASSES = 'matrix-text-cell-readonly block px-2 py-1 text-sm text-gray-700 whitespace-pre-wrap break-words';

/** Options of a dropdown column: trimmed, non-empty, de-duplicated, in builder order. */
export function __matrixSelectOptions(column) {
    const raw = column && Array.isArray(column.options) ? column.options : [];
    const seen = new Set();
    const out = [];
    raw.forEach((option) => {
        const text = String(option ?? '').trim();
        if (text && !seen.has(text)) {
            seen.add(text);
            out.push(text);
        }
    });
    return out;
}

/** True for a text/dropdown cell control (input, select or read-only span). */
export function __isMatrixTextCellControl(el) {
    return !!(el && el.dataset && isMatrixTextColumnType(el.dataset.columnType));
}

/** Saved scalar for a text cell (legacy {original, modified} objects are unwrapped). */
function _textCellScalar(raw) {
    if (raw === null || raw === undefined) return '';
    if (typeof raw === 'object') {
        const inner = raw.modified !== undefined && raw.modified !== null && raw.modified !== ''
            ? raw.modified
            : raw.original;
        return inner === null || inner === undefined ? '' : String(inner);
    }
    return String(raw);
}

/** Current text of a text/dropdown cell, trimmed. */
export function __readMatrixTextCellValue(el) {
    if (!el) return '';
    if (el.tagName === 'SPAN') return String(el.textContent || '').trim();
    return String(el.value ?? '').trim();
}

/**
 * Show a saved value in a text/dropdown cell. A saved choice that is no longer one
 * of the column's options is added to the dropdown so it stays visible and saved.
 */
export function __setMatrixTextCellValue(el, raw) {
    if (!el) return;
    const value = _textCellScalar(raw);
    if (el.tagName === 'SELECT') {
        if (value && !Array.from(el.options).some((option) => option.value === value)) {
            const option = document.createElement('option');
            option.value = value;
            option.textContent = value;
            el.appendChild(option);
        }
        el.value = value;
        return;
    }
    if (el.tagName === 'SPAN') {
        el.textContent = value;
        return;
    }
    el.value = value;
}

/**
 * Build the control for one text/dropdown cell.
 * @param {Object} column - matrix column config ({name, type, options})
 * @param {Object} opts - {rowId, rowRef, columnName, cellKey, ariaLabel, canEdit, maxLength}
 *   rowRef is the value for data-row (row label for list rows, row id for added rows).
 *   maxLength caps a text cell (the server cuts longer text: MATRIX_TEXT_CELL_MAX_LENGTH).
 */
export function __createMatrixTextCellControl(column, {
    rowId, rowRef, columnName, cellKey, ariaLabel, canEdit = true, maxLength = 0,
} = {}) {
    const type = column && column.type === 'select' ? 'select' : 'text';
    let el;
    if (!canEdit) {
        el = document.createElement('span');
        el.className = READONLY_CELL_CLASSES;
    } else if (type === 'select') {
        el = document.createElement('select');
        el.className = `${MATRIX_TEXT_CELL_CLASS} matrix-select-cell ${EDITABLE_CONTROL_CLASSES}`;
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = _t('Select...');
        el.appendChild(placeholder);
        __matrixSelectOptions(column).forEach((text) => {
            const option = document.createElement('option');
            option.value = text;
            option.textContent = text;
            el.appendChild(option);
        });
        el.setAttribute('autocomplete', 'off');
    } else {
        el = document.createElement('textarea');
        el.rows = 1;
        el.className = `${MATRIX_TEXT_CELL_CLASS} ${EDITABLE_CONTROL_CLASSES}`;
        el.setAttribute('autocomplete', 'off');
        const max = Number(maxLength);
        if (Number.isFinite(max) && max > 0) el.maxLength = max;
    }
    el.setAttribute('data-row', String(rowRef ?? rowId ?? ''));
    el.setAttribute('data-row-id', String(rowId ?? ''));
    el.setAttribute('data-column', String(columnName ?? ''));
    el.setAttribute('data-cell-key', String(cellKey ?? ''));
    el.setAttribute('data-column-type', type);
    if (ariaLabel) el.setAttribute('aria-label', ariaLabel);
    return el;
}
