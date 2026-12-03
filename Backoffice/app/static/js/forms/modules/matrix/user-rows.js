/**
 * Rows the person filling the form adds themselves ("Add row") in a manual matrix
 * whose builder config has `allow_user_rows: true`.
 *
 * Storage (same flat object as every other matrix cell):
 *   "<rowId>_<column>"      cell value (numbers as numbers, text/dropdown as strings)
 *   "row_label|<rowId>"     the row name typed by the user ('' when only cells are filled)
 *
 * Row ids are generated here, never derived from the name, so renaming a row keeps
 * its cells: "u" + creation time in base 36 (zero-padded) + a random suffix. Plain
 * string order is creation order, which is how rows come back on reload.
 *
 * Fixed (builder) rows are rendered by matrix_table.html and stay above these rows.
 * A row with neither a name nor a value is dropped when the form is saved.
 */
import { debugLog } from '../debug.js';
import { _t, MATRIX_ROW_LABEL_PREFIX } from './shared.js';
import {
    __matrixAllowsUserRows,
    __parseMatrixCellKey,
    __serializeMatrixData,
    __strictConfigFlag,
} from './formatting.js';

/** Keep in sync with MATRIX_USER_ROW_ID_RE in app/utils/api/api_serialization.py. */
export const MATRIX_USER_ROW_ID_RE = /^u[0-9a-z]{9,}$/;
const USER_ROW_TIME_WIDTH = 9;
const USER_ROW_SUFFIX_LENGTH = 4;
/** Fallback limits; matrix_table.html passes the server values (app/utils/forms/matrix_user_rows.py). */
const DEFAULT_USER_ROWS_MAX = 200;
const DEFAULT_USER_ROW_LABEL_MAX = 500;
/** Stands for the row name in aria-labels until the name is known (never typed by anyone). */
const ROW_NAME_TOKEN = '\u2063row\u2063';

function _positiveInt(raw, fallback) {
    const n = parseInt(raw, 10);
    return Number.isFinite(n) && n > 0 ? n : fallback;
}

/** Most added rows a matrix may have (data-user-rows-max on the container). */
export function __userRowsMax(container) {
    return _positiveInt(container?.getAttribute?.('data-user-rows-max'), DEFAULT_USER_ROWS_MAX);
}

/**
 * Accessible name of an added row: its typed name, else "Row <n>" where n is its
 * position among the table's data rows (fixed rows count, so the number matches what
 * a sighted user sees).
 */
export function __userRowAccessibleName(label, position, numberedTemplate) {
    const name = String(label ?? '').trim();
    if (name) return name;
    const template = String(numberedTemplate || 'Row {n}');
    return template.includes('{n}') ? template.split('{n}').join(String(position)) : `${template} ${position}`;
}

/**
 * New row id that sorts after every id in `existingIds`.
 * @param {Iterable<string>} existingIds
 * @param {number} now - milliseconds (Date.now())
 * @param {() => number} random
 */
export function generateUserRowId(existingIds = [], now = Date.now(), random = Math.random) {
    const existing = new Set();
    let latest = -1;
    for (const raw of existingIds || []) {
        const id = String(raw);
        existing.add(id);
        const match = /^u([0-9a-z]{9})/.exec(id);
        if (match) {
            const time = parseInt(match[1], 36);
            if (Number.isFinite(time) && time > latest) latest = time;
        }
    }
    let time = Math.max(Math.floor(Number(now) || 0), latest + 1);
    for (;;) {
        let suffix = '';
        for (let i = 0; i < USER_ROW_SUFFIX_LENGTH; i += 1) {
            suffix += Math.floor(Math.min(Math.max(random(), 0), 0.999999) * 36).toString(36);
        }
        const id = `u${time.toString(36).padStart(USER_ROW_TIME_WIDTH, '0')}${suffix}`;
        if (!existing.has(id)) return id;
        time += 1;
    }
}

/**
 * Added rows found in saved matrix data, in creation order.
 * A row is known by its "row_label|<id>" key, or by cells under a generated id.
 * @param {Object} data - matrix data
 * @param {Object} config - matrix config (columns are used to split cell keys)
 * @param {Iterable<string>} fixedRowIds - ids of rows rendered from the builder config
 * @returns {Array<{id: string, label: string}>}
 */
export function __extractMatrixUserRows(data, config, fixedRowIds = []) {
    const ids = new Set();
    const labels = {};
    Object.keys(data || {}).forEach((key) => {
        if (key.startsWith(MATRIX_ROW_LABEL_PREFIX)) {
            const id = key.slice(MATRIX_ROW_LABEL_PREFIX.length);
            // Same rule as the server: only ids the form generates are added rows.
            if (id && MATRIX_USER_ROW_ID_RE.test(id)) {
                ids.add(id);
                const raw = data[key];
                labels[id] = raw === null || raw === undefined ? '' : String(raw);
            }
            return;
        }
        if (key.startsWith('_')) return;
        const parsed = __parseMatrixCellKey(key, config);
        if (parsed && MATRIX_USER_ROW_ID_RE.test(parsed.rowId)) ids.add(parsed.rowId);
    });
    for (const fixed of fixedRowIds || []) ids.delete(String(fixed));
    return Array.from(ids).sort().map((id) => ({ id, label: labels[id] ?? '' }));
}

/** True when a stored cell counts as filled in ("0" is a number; an unticked box is not). */
function _cellHasValue(raw, column) {
    if (raw === null || raw === undefined) return false;
    let value = raw;
    if (typeof raw === 'object') {
        value = raw.modified !== undefined && raw.modified !== null && raw.modified !== ''
            ? raw.modified
            : raw.original;
        if (value === null || value === undefined) return false;
    }
    if (column && typeof column === 'object' && column.type === 'tick') {
        return value === 1 || value === '1' || value === true || value === 'true';
    }
    return String(value).trim() !== '';
}

/** True when any cell of `rowId` holds a value. */
export function __userRowHasCellValues(config, data, rowId) {
    const columns = (config && config.columns) || [];
    return Object.keys(data || {}).some((key) => {
        if (key.startsWith('_') || key.startsWith(MATRIX_ROW_LABEL_PREFIX)) return false;
        const parsed = __parseMatrixCellKey(key, config);
        if (!parsed || parsed.rowId !== String(rowId)) return false;
        const column = columns.find((col) => col && typeof col === 'object' && col.name === parsed.columnName);
        return _cellHasValue(data[key], column);
    });
}

/**
 * Before saving: drop added rows that have neither a name nor a value, and make sure
 * every other added row keeps its "row_label|<id>" key (possibly '').
 * Mutates and returns `data`.
 */
export function __finalizeUserRowLabels(data, config, rows) {
    (rows || []).forEach(({ id, label }) => {
        if (!id) return;
        const key = `${MATRIX_ROW_LABEL_PREFIX}${id}`;
        const name = String(label ?? '').trim();
        if (!name && !__userRowHasCellValues(config, data, id)) {
            delete data[key];
        } else {
            data[key] = name;
        }
    });
    return data;
}

export const matrixUserRowsMixin = {

_userRowsTbody(container) {
    if (!container) return null;
    return container.querySelector('tbody[id*="matrix-tbody-"]') || container.querySelector('tbody');
},

_userRowElements(container) {
    if (!container) return [];
    return Array.from(container.querySelectorAll('tr.matrix-user-row'));
},

/** Rows currently shown as added rows: [{id, label}] (the label as typed). */
_userRowsFromDom(container) {
    return this._userRowElements(container).map((tr) => {
        const input = tr.querySelector('.matrix-user-row-label-input');
        const span = tr.querySelector('.matrix-user-row-label');
        const label = input ? input.value : (span ? span.textContent : '');
        return { id: tr.getAttribute('data-row-id') || '', label: String(label || '').trim() };
    });
},

/** Re-serialize matrix.data into the hidden field after a change made here. */
_writeUserRowsHiddenField(matrix) {
    if (!matrix || !matrix.container) return;
    this.sanitizeMatrixData(matrix);
    matrix.hiddenField = matrix.container.querySelector('input[type="hidden"][name^="field_value"]')
        || matrix.container.querySelector('input[type="hidden"]');
    if (matrix.hiddenField) {
        matrix.hiddenField.value = __serializeMatrixData(matrix.data);
    }
},

/** Build the <tr> for one added row (cells are empty; values are filled by the restore pass). */
_buildUserRow(matrix, rowId, label) {
    const container = matrix.container;
    const config = matrix.config || {};
    const columns = config.columns || [];
    const canEdit = this._canEditMatrix(container);
    const shownLabel = String(label ?? '').trim();
    // aria-labels carry a token for the row name; _refreshUserRowNames fills in the
    // typed name or "Row <n>" (and keeps it right after renames and removals).
    const ariaRow = ROW_NAME_TOKEN;

    const row = document.createElement('tr');
    row.className = 'matrix-data-row matrix-user-row group';
    row.setAttribute('role', 'row');
    row.setAttribute('data-row-id', rowId);
    // Ids, not names, identify these rows (names can repeat, be blank or change).
    row.setAttribute('data-row-label', rowId);
    row.setAttribute('data-user-row', 'true');
    row.setAttribute('data-is-auto-loaded', 'false');

    const headerCell = document.createElement('td');
    headerCell.className = 'border border-gray-300 font-medium text-gray-700 bg-gray-50 matrix-user-row-header';
    headerCell.setAttribute('role', 'rowheader');
    headerCell.setAttribute('scope', 'row');

    if (canEdit) {
        const wrap = document.createElement('div');
        wrap.className = 'flex items-center gap-1';

        const labelInput = document.createElement('input');
        labelInput.type = 'text';
        labelInput.className = 'matrix-user-row-label-input flex-1 min-w-0 w-full px-2 py-1 border-0 bg-transparent text-sm font-medium focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-blue-500';
        labelInput.value = shownLabel;
        labelInput.placeholder = container.getAttribute('data-user-row-label-placeholder') || _t('Row label');
        labelInput.maxLength = _positiveInt(container.getAttribute('data-user-row-label-max'), DEFAULT_USER_ROW_LABEL_MAX);
        labelInput.setAttribute('aria-label', labelInput.placeholder);
        labelInput.setAttribute('data-aria-template', `${ROW_NAME_TOKEN}: ${labelInput.placeholder}`);
        labelInput.setAttribute('autocomplete', 'off');
        labelInput.setAttribute('data-row-id', rowId);
        wrap.appendChild(labelInput);

        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'remove-matrix-row-btn shrink-0 p-1 rounded text-xs text-red-600 hover:text-red-800 hover:bg-red-50 focus:outline-none focus-visible:ring-1 focus-visible:ring-red-300';
        const removeTitle = container.getAttribute('data-user-row-remove-title') || _t('Remove row');
        removeBtn.title = removeTitle;
        removeBtn.setAttribute('aria-label', removeTitle);
        removeBtn.setAttribute('data-aria-template', `${removeTitle}: ${ROW_NAME_TOKEN}`);
        const icon = document.createElement('i');
        icon.className = 'fas fa-times w-3 h-3';
        icon.setAttribute('aria-hidden', 'true');
        removeBtn.appendChild(icon);
        wrap.appendChild(removeBtn);

        headerCell.appendChild(wrap);
    } else {
        const span = document.createElement('span');
        span.className = 'matrix-user-row-label block px-2 py-1 whitespace-pre-wrap break-words';
        span.textContent = shownLabel;
        headerCell.appendChild(span);
    }
    row.appendChild(headerCell);

    columns.forEach((column, columnIndex) => {
        row.appendChild(this._buildMatrixRowCell(matrix, container, column, columnIndex, rowId, rowId, {
            userRow: true,
            ariaRowLabel: ariaRow,
        }));
    });
    this._insertMatrixRowTotalCell(row, matrix, container, rowId, rowId, ariaRow);
    row.querySelectorAll('[aria-label]').forEach((el) => {
        const aria = el.getAttribute('aria-label') || '';
        if (aria.includes(ROW_NAME_TOKEN)) el.setAttribute('data-aria-template', aria);
    });
    return row;
},

/**
 * Put each added row's accessible name (typed name, else "Row <n>") into the
 * aria-labels of its controls. Run after rows are added, removed or renamed.
 */
_refreshUserRowNames(container) {
    const tbody = this._userRowsTbody(container);
    if (!tbody) return;
    const numbered = container.getAttribute('data-user-row-numbered') || '';
    const dataRows = Array.from(tbody.querySelectorAll('tr.matrix-data-row'));
    dataRows.forEach((tr, index) => {
        if (!tr.classList.contains('matrix-user-row')) return;
        const input = tr.querySelector('.matrix-user-row-label-input');
        const span = tr.querySelector('span.matrix-user-row-label');
        const typed = input ? input.value : (span ? span.textContent : '');
        const name = __userRowAccessibleName(typed, index + 1, numbered);
        tr.setAttribute('data-accessible-name', name);
        tr.querySelectorAll('[data-aria-template]').forEach((el) => {
            el.setAttribute('aria-label', el.getAttribute('data-aria-template').split(ROW_NAME_TOKEN).join(name));
        });
    });
},

/** Disable "Add row" once the limit of added rows is reached. */
_updateAddUserRowButton(container) {
    const button = container?.querySelector('.matrix-add-user-row-btn');
    if (!button || !this._canEditMatrix(container)) return;
    const full = this._userRowElements(container).length >= __userRowsMax(container);
    button.disabled = full;
    button.setAttribute('aria-disabled', full ? 'true' : 'false');
},

_insertUserRow(tbody, row) {
    const insertBefore = this._getMatrixDataRowInsertBefore(tbody);
    if (insertBefore) {
        tbody.insertBefore(row, insertBefore);
    } else {
        tbody.appendChild(row);
    }
},

/**
 * Rebuild the added rows from matrix.data (initial load, draft restore, setMatrixData).
 * Cell values are filled afterwards by restoreStaticMatrixValues.
 */
restoreUserRows(fieldId) {
    const matrix = this.matrices.get(String(fieldId));
    if (!matrix || !matrix.container || !__matrixAllowsUserRows(matrix.config)) return;
    const tbody = this._userRowsTbody(matrix.container);
    if (!tbody) return;

    this._userRowElements(matrix.container).forEach((tr) => {
        this.cleanupRowTooltips(tr);
        tr.remove();
    });

    const fixedIds = new Set();
    tbody.querySelectorAll('tr.matrix-data-row').forEach((tr) => {
        const id = tr.getAttribute('data-row-id');
        if (id) fixedIds.add(id);
    });
    (matrix.config.rows || []).forEach((row) => {
        const id = typeof row === 'string' ? row : (row && row.text) || '';
        if (id) fixedIds.add(id);
    });

    const rows = __extractMatrixUserRows(matrix.data || {}, matrix.config, fixedIds);
    rows.forEach(({ id, label }) => {
        this._insertUserRow(tbody, this._buildUserRow(matrix, id, label));
    });
    this._ensureTotalsRowAtTop(tbody);
    // start_with_row: an empty table shows one blank row to type in (nothing is stored until something is typed)
    if (rows.length === 0 && __strictConfigFlag(matrix.config.start_with_row) && this._canEditMatrix(matrix.container)) {
        this.addUserRow(fieldId, { focus: false });
    }
    this._refreshUserRowNames(matrix.container);
    this._updateAddUserRowButton(matrix.container);
    debugLog('matrix-handler', `Restored ${rows.length} added row(s) for matrix ${fieldId}`);
},

/** "Add row" button: append an empty row and focus its name. */
handleAddUserRowClick(button) {
    const container = button?.closest('.matrix-container');
    const fieldId = container?.dataset?.fieldId;
    if (!fieldId || !this._canEditMatrix(container)) return;
    let matrix = this.matrices.get(String(fieldId));
    if (!matrix || matrix.container !== container) {
        matrix = this._registerMatrixFromDom(container, fieldId) || matrix;
    }
    if (!matrix || !__matrixAllowsUserRows(matrix.config)) return;
    this.addUserRow(fieldId);
},

addUserRow(fieldId, { focus = true } = {}) {
    const matrix = this.matrices.get(String(fieldId));
    if (!matrix || !matrix.container) return null;
    const tbody = this._userRowsTbody(matrix.container);
    if (!tbody) return null;
    if (this._userRowElements(matrix.container).length >= __userRowsMax(matrix.container)) {
        this._updateAddUserRowButton(matrix.container);
        return null;
    }

    const existingIds = new Set(this._userRowElements(matrix.container).map((tr) => tr.getAttribute('data-row-id')));
    Object.keys(matrix.data || {}).forEach((key) => {
        if (key.startsWith(MATRIX_ROW_LABEL_PREFIX)) existingIds.add(key.slice(MATRIX_ROW_LABEL_PREFIX.length));
    });
    const rowId = generateUserRowId(existingIds);
    const row = this._buildUserRow(matrix, rowId, '');
    this._insertUserRow(tbody, row);
    this._ensureTotalsRowAtTop(tbody);
    this.calculateMatrixTotals(String(fieldId));
    this._lockMatrixContainerIfReadOnly(matrix.container);
    this._refreshUserRowNames(matrix.container);
    this._updateAddUserRowButton(matrix.container);
    if (focus) {
        row.querySelector('.matrix-user-row-label-input')?.focus();
    }
    debugLog('matrix-handler', `Added row ${rowId} to matrix ${fieldId}`);
    return rowId;
},

/** Typing a row name: store it under row_label|<rowId>, never under a new id. */
handleUserRowLabelInput(input) {
    const container = input?.closest('.matrix-container');
    const fieldId = container?.dataset?.fieldId;
    if (!fieldId || !this._canEditMatrix(container) || input.disabled) return;
    const matrix = this.matrices.get(String(fieldId));
    if (!matrix) return;
    const rowId = input.getAttribute('data-row-id') || input.closest('tr')?.getAttribute('data-row-id');
    if (!rowId) return;

    const key = `${MATRIX_ROW_LABEL_PREFIX}${rowId}`;
    const label = String(input.value || '').trim();
    if (label) {
        matrix.data[key] = label;
    } else if (__userRowHasCellValues(matrix.config, matrix.data, rowId)) {
        matrix.data[key] = '';
    } else {
        delete matrix.data[key];
    }
    this._writeUserRowsHiddenField(matrix);
    this._refreshUserRowNames(container);
},

/** Neither a name nor a value: removed without asking. */
_userRowIsEmpty(fieldId, row) {
    const matrix = this.matrices.get(String(fieldId));
    if (!matrix || !row) return false;
    const rowId = row.getAttribute('data-row-id');
    const input = row.querySelector('.matrix-user-row-label-input');
    const label = input ? String(input.value || '').trim() : String(matrix.data?.[`${MATRIX_ROW_LABEL_PREFIX}${rowId}`] ?? '').trim();
    return !label && !__userRowHasCellValues(matrix.config, matrix.data, rowId);
},

_userRowDisplayLabel(row) {
    const input = row?.querySelector('.matrix-user-row-label-input');
    const label = String(input?.value || '').trim();
    if (label) return label;
    const named = row?.getAttribute('data-accessible-name');
    if (named) return named;
    const container = row?.closest('.matrix-container');
    return container?.getAttribute('data-user-row-unnamed') || '';
},

/**
 * Where keyboard focus goes when an added row is removed: the name (or first control)
 * of the next row, else of the previous row, else the "Add row" button.
 */
_focusTargetAfterUserRowRemoval(row) {
    const focusable = (tr) => tr && Array.from(tr.querySelectorAll(
        '.matrix-user-row-label-input, input[data-cell-key], select[data-cell-key], textarea[data-cell-key], button'
    )).find((el) => !el.disabled && el.type !== 'hidden' && !el.hidden);
    let next = row?.nextElementSibling;
    while (next && !next.classList.contains('matrix-data-row')) next = next.nextElementSibling;
    let prev = row?.previousElementSibling;
    while (prev && !prev.classList.contains('matrix-data-row')) prev = prev.previousElementSibling;
    const container = row?.closest('.matrix-container');
    return focusable(next) || focusable(prev)
        || container?.querySelector('.matrix-add-user-row-btn:not([disabled])') || null;
},

/** Applied to the payload that is about to be saved (see collectMatrixData). */
_finalizeUserRowsForSave(matrix, dataToSave) {
    if (!matrix || !__matrixAllowsUserRows(matrix.config)) return dataToSave;
    return __finalizeUserRowLabels(dataToSave, matrix.config, this._userRowsFromDom(matrix.container));
},

/** Enter in a row name or text cell moves to the next control of the row (never submits). */
_focusNextControlInRow(el) {
    const row = el?.closest('tr');
    if (!row) return;
    const controls = Array.from(row.querySelectorAll(
        '.matrix-user-row-label-input, input[data-cell-key], select[data-cell-key], textarea[data-cell-key]'
    )).filter((control) => !control.disabled && control.type !== 'hidden');
    const index = controls.indexOf(el);
    const next = index >= 0 ? controls[index + 1] : null;
    if (next) {
        next.focus();
        if (typeof next.select === 'function' && next.tagName === 'INPUT' && next.type !== 'checkbox') {
            next.select();
        }
    }
},
};
