/** Matrix validation helpers. */

import { _t, MATRIX_ROW_LABEL_PREFIX } from './shared.js';
import { __readMatrixMaxDecimals, __rawValueHasNonZeroFraction, __syncWholeNumberViolationHighlight, __strictConfigFlag } from './formatting.js';
import { __rowTotalManualEnabled, __rowTotalValidation, __updateRowTotalConflict, __storedRowTotalManualScalar } from './totals.js';
import { __isMatrixTextCellControl } from './text-cells.js';

/**
 * False for calculated and read-only lookup (variable) columns: the form fills those.
 * Same as _person_fills_column in app/utils/forms/matrix_user_rows.py.
 */
export function __matrixPersonFillsColumn(column) {
    if (!column || typeof column !== 'object') return false;
    const type = column.type || 'number';
    if (type === 'calculated') return false;
    const isVariable = column.is_variable === true || type === 'variable';
    if (isVariable && column.variable_readonly !== false) return false;
    return true;
}

/** Names of the columns marked "required" that a person fills in. */
export function __requiredMatrixColumnNames(config) {
    const columns = (config && (config.columns || (config.matrix_config || {}).columns)) || [];
    return columns
        .filter((column) => column && column.name && __strictConfigFlag(column.required) && __matrixPersonFillsColumn(column))
        .map((column) => String(column.name));
}

function _matrixControlFilled(control) {
    if (control.type === 'checkbox') return control.checked;
    return String(control.value ?? '').trim() !== '';
}

/**
 * Empty cells of required columns, as a list of controls.
 *
 * One rule for the browser and the server (matrix_required_column_gaps in
 * app/utils/forms/matrix_user_rows.py): a required column needs a value in every row
 * that has any value (a cell a person fills, or the name of an added row). Rows with
 * nothing in them, such as the blank row a table can start with, are ignored, and so
 * are disabled cells (not applicable, or a header that still has to be chosen).
 */
export function __matrixRequiredColumnGaps(container, config) {
    const required = __requiredMatrixColumnNames(config);
    if (!container || !required.length) return [];
    const columns = (config.columns || (config.matrix_config || {}).columns || []);
    const personFilled = new Set(columns.filter(__matrixPersonFillsColumn).map((column) => String(column.name)));
    const gaps = [];
    container.querySelectorAll('tr.matrix-data-row').forEach((tr) => {
        const controls = Array.from(tr.querySelectorAll(
            'input[data-cell-key], textarea[data-cell-key], select[data-cell-key]'
        )).filter((control) => control.type !== 'hidden' && control.getAttribute('data-is-row-total') !== 'true');
        const name = tr.querySelector('.matrix-user-row-label-input');
        const hasData = (name && String(name.value || '').trim() !== '')
            || controls.some((control) => personFilled.has(control.getAttribute('data-column')) && _matrixControlFilled(control));
        if (!hasData) return;
        controls.forEach((control) => {
            if (!required.includes(control.getAttribute('data-column'))) return;
            if (control.disabled || _matrixControlFilled(control)) return;
            gaps.push(control);
        });
    });
    return gaps;
}

export const matrixValidationMixin = {
/**
 * Return the first validation message for a matrix cell, or null if valid.
 */
getMatrixInputValidationMessage(input) {
    if (!input || input.type === 'checkbox') return null;
    if (input.getAttribute('data-is-row-total') === 'true') return null;
    // Free text and dropdown choices are not numbers.
    if (__isMatrixTextCellControl(input)) return null;

    const container = input.closest('.matrix-container');
    const fieldId = container?.dataset?.fieldId;
    if (!fieldId || !this.matrices.get(fieldId)) return null;

    const value = parseFloat(
        window.__numericUnformat
            ? window.__numericUnformat(input.value, __readMatrixMaxDecimals(input))
            : input.value
    );
    const errors = [];

    if (input.value && isNaN(value)) {
        errors.push(_t('Please enter a valid number'));
    }
    if (!isNaN(value) && value < 0) {
        errors.push(_t('Value cannot be negative'));
    }

    const maxDecimals = __readMatrixMaxDecimals(input);
    if (maxDecimals === 0 && input.value && __rawValueHasNonZeroFraction(input.value, maxDecimals)) {
        errors.push(_t('This column requires a whole number. Please correct the decimal value.'));
    }

    return errors[0] || null;
},


buildMatrixValidationError(input, message, type = 'matrix_cell') {
    const matrixContainer = input?.closest?.('.matrix-container');
    const formItemBlock = matrixContainer?.closest('.form-item-block');
    const fieldId = matrixContainer?.dataset?.fieldId;

    let matrixLabel = '';
    if (fieldId) {
        const labelEl = document.getElementById(`field-${fieldId}`);
        if (labelEl) matrixLabel = labelEl.textContent.replace(/\*/g, '').trim();
    }
    if (!matrixLabel && formItemBlock) {
        const labelEl = formItemBlock.querySelector('label');
        if (labelEl) matrixLabel = labelEl.textContent.replace(/\*/g, '').trim();
    }

    // Added rows have generated ids; show their name (or "Row <n>") instead.
    const rowLabel = input.closest?.('tr')?.getAttribute('data-accessible-name')
        || input.getAttribute('data-row') || input.getAttribute('data-row-id') || '';
    const columnLabel = input.getAttribute('data-column') || '';

    let fullMessage = message;
    const locationParts = [];
    if (matrixLabel) locationParts.push(matrixLabel);
    if (rowLabel && columnLabel) locationParts.push(`${rowLabel} / ${columnLabel}`);
    else if (columnLabel) locationParts.push(columnLabel);
    if (locationParts.length) {
        fullMessage = `${locationParts.join(' — ')}: ${message}`;
    }

    return {
        field: input,
        container: formItemBlock || matrixContainer || input,
        message: fullMessage,
        type,
    };
},

/**
 * Collect matrix validation errors for the form-level error summary.
 */
collectMatrixValidationErrors() {
    const errors = [];

    this.matrices.forEach((matrix, fieldId) => {
        if (!matrix.container.isConnected) {
            this.cleanupMatrix(fieldId);
            return;
        }

        const container = matrix.container;
        const formItemBlock = container.closest('.form-item-block');
        if (
            (formItemBlock && formItemBlock.closest('.relevance-hidden'))
            || container.closest('.relevance-hidden')
        ) {
            return;
        }
        const inputs = container.querySelectorAll('input[type="number"], input[data-numeric="true"]');

        inputs.forEach((input) => {
            const message = this.getMatrixInputValidationMessage(input);
            if (message) {
                errors.push(this.buildMatrixValidationError(input, message));
                this.showInputError(input, message);
            } else {
                this.clearInputError(input);
            }
        });

        if (matrix.config.is_required) {
            const hasData = this.hasMatrixData(fieldId);
            if (!hasData) {
                const msg = _t('This field is required. Please enter at least one value.');
                this.showMatrixError(fieldId, msg);
                const fallbackField = container.querySelector('input[data-cell-key]') || container;
                let matrixLabel = '';
                const labelEl = fieldId ? document.getElementById(`field-${fieldId}`) : null;
                if (labelEl) matrixLabel = labelEl.textContent.replace(/\*/g, '').trim();
                errors.push({
                    field: fallbackField,
                    container: formItemBlock || container,
                    message: matrixLabel ? `${matrixLabel}: ${msg}` : msg,
                    type: 'matrix_required',
                });
            } else {
                this.clearMatrixError(fieldId);
            }
        } else {
            this.clearMatrixError(fieldId);
        }

        // Columns marked "required": a value in every row that has data (see __matrixRequiredColumnGaps).
        errors.push(...this.collectMatrixRequiredColumnErrors(fieldId));

        if (__rowTotalManualEnabled(matrix.config) && !this.validateRowTotalConflictsForMatrix(fieldId)) {
            const validation = __rowTotalValidation(matrix.config);
            const msg = validation === 'partial'
                ? _t('One or more manual row totals are lower than the breakdown sum.')
                : _t('One or more row totals do not match their breakdown sums. Correct the totals or use “Restore to calculated”.');
            const fallbackField = container.querySelector('input.row-total-input')
                || container.querySelector('input[data-cell-key]')
                || container;
            let matrixLabel = '';
            const labelEl = fieldId ? document.getElementById(`field-${fieldId}`) : null;
            if (labelEl) matrixLabel = labelEl.textContent.replace(/\*/g, '').trim();
            errors.push({
                field: fallbackField,
                container: formItemBlock || container,
                message: matrixLabel ? `${matrixLabel}: ${msg}` : msg,
                type: 'matrix_row_total',
            });
        }
    });

    return errors;
},

/**
 * Errors for required columns left empty in rows that have data (and clear the
 * marks on cells that are now filled).
 */
collectMatrixRequiredColumnErrors(fieldId) {
    const matrix = this.matrices.get(fieldId);
    const container = matrix?.container;
    if (!container || !this._canEditMatrix(container)) return [];
    const required = __requiredMatrixColumnNames(matrix.config);
    if (!required.length) return [];
    const block = container.closest('.form-item-block') || container.parentElement || document;
    const markedNotAvailable = block.querySelector(
        `input[name="matrix_${fieldId}_data_not_available"]:checked, input[name="matrix_${fieldId}_not_applicable"]:checked`
    );
    const gaps = markedNotAvailable ? [] : __matrixRequiredColumnGaps(container, matrix.config);
    const message = container.getAttribute('data-required-column-message') || _t('This field is required.');
    const gapSet = new Set(gaps);
    // Clear the mark on cells that are fine now (a number cell keeps its number error).
    container.querySelectorAll('input[data-cell-key], textarea[data-cell-key], select[data-cell-key]').forEach((control) => {
        if (gapSet.has(control) || !required.includes(control.getAttribute('data-column'))) return;
        if (this.getMatrixInputValidationMessage(control)) return;
        this.clearInputError(control);
    });
    return gaps.map((control) => {
        this.showInputError(control, message);
        return this.buildMatrixValidationError(control, message, 'matrix_required_column');
    });
},

/**
 * Validate a single matrix input
 */
validateMatrixInput(input) {
    const message = this.getMatrixInputValidationMessage(input);
    if (message) {
        this.showInputError(input, message);
        return false;
    }
    this.clearInputError(input);
    return true;
},

/**
 * Validate all matrices
 */
validateAllMatrices() {
    return this.collectMatrixValidationErrors().length === 0;
},

/**
 * Validate row-total conflicts for a single matrix field.
 */
validateRowTotalConflictsForMatrix(fieldId) {
    const matrix = this.matrices.get(fieldId);
    if (!matrix || !matrix.container.isConnected) return true;
    if (!__rowTotalManualEnabled(matrix.config)) return true;

    const validation = __rowTotalValidation(matrix.config);
    const inputs = matrix.container.querySelectorAll('input.row-total-input');
    let matrixValid = true;

    inputs.forEach((input) => {
        const autoSum = parseFloat(input.getAttribute('data-original-value')) || 0;
        const stored = matrix.data[input.dataset.cellKey];
        const manualScalar = __storedRowTotalManualScalar(stored);
        const manualVal = manualScalar != null ? manualScalar : autoSum;
        const isManuallyModified = manualScalar != null && manualScalar !== autoSum;
        const conflictType = __updateRowTotalConflict(input, autoSum, isManuallyModified ? manualVal : '', validation, isManuallyModified);
        if (conflictType === 'error') {
            matrixValid = false;
        }
    });

    if (!matrixValid) {
        const msg = validation === 'partial'
            ? _t('One or more manual row totals are lower than the breakdown sum.')
            : _t('One or more row totals do not match their breakdown sums. Correct the totals or use “Restore to calculated”.');
        this.showMatrixError(fieldId, msg);
    }

    return matrixValid;
},

/**
 * Validate row-total vs breakdown conflicts across all matrices.
 */
validateRowTotalConflicts() {
    let allValid = true;
    this.matrices.forEach((matrix, fieldId) => {
        if (!__rowTotalManualEnabled(matrix.config)) return;
        if (!this.validateRowTotalConflictsForMatrix(fieldId)) {
            allValid = false;
        }
    });
    return allValid;
},

/**
 * Check if matrix has any data
 */
hasMatrixData(fieldId) {
    const matrix = this.matrices.get(fieldId);
    if (!matrix) return false;

    const data = matrix.data || {};
    return Object.entries(data).some(([key, value]) => {
        if (key === '_table' || (typeof key === 'string' && key.startsWith('_'))) return false;
        // The name of an added row is not an answer on its own (same rule as completion).
        if (typeof key === 'string' && key.startsWith(MATRIX_ROW_LABEL_PREFIX)) return false;
        if (value === null || value === undefined || value === '') return false;
        if (typeof value === 'object') {
            const inner = value.value ?? value.modified;
            return inner !== undefined && inner !== null && inner !== '';
        }
        // 0 is a real saved cell (see updateMatrixData); do not treat it as empty.
        return true;
    });
},

/**
 * Show error for a specific input
 */
showInputError(input, message) {
    input.classList.add('border-red-500', 'focus:ring-red-500', 'focus:border-red-500');
    input.classList.remove('focus:ring-blue-500', 'focus:border-blue-500');

    // Add error message near the input
    let errorElement = input.parentNode.querySelector('.input-error-message');
    if (!errorElement) {
        errorElement = document.createElement('div');
        errorElement.className = 'input-error-message text-red-600 text-xs mt-1';
        input.parentNode.appendChild(errorElement);
    }
    errorElement.textContent = message;
    errorElement.style.display = 'block';
},

/**
 * Clear error for a specific input
 */
clearInputError(input) {
    input.classList.remove('border-red-500', 'focus:ring-red-500', 'focus:border-red-500');
    input.classList.add('focus:ring-blue-500', 'focus:border-blue-500');

    const errorElement = input.parentNode.querySelector('.input-error-message');
    if (errorElement) {
        errorElement.style.display = 'none';
    }
},

/**
 * Show error for entire matrix
 */
showMatrixError(fieldId, message) {
    const matrix = this.matrices.get(fieldId);
    if (!matrix) return;

    const container = matrix.container;
    const errorElement = container.querySelector('#matrix-error-' + fieldId);
    if (errorElement) {
        errorElement.textContent = message;
        errorElement.style.display = 'block';
    }
},

/**
 * Clear error for entire matrix
 */
clearMatrixError(fieldId) {
    const matrix = this.matrices.get(fieldId);
    if (!matrix) return;

    const container = matrix.container;
    const errorElement = container.querySelector('#matrix-error-' + fieldId);
    if (errorElement) {
        errorElement.style.display = 'none';
    }
},

/**
 * Highlight whole-number column cells that still contain a decimal fraction.
 */
applyWholeNumberViolationHighlighting(fieldId) {
    const matrix = this.matrices.get(fieldId);
    if (!matrix?.container) return;

    matrix.container.querySelectorAll('input[data-cell-key]').forEach((input) => {
        if (input.type === 'checkbox') return;
        if (input.getAttribute('data-is-row-total') === 'true') return;
        __syncWholeNumberViolationHighlight(input);
    });
}
};
