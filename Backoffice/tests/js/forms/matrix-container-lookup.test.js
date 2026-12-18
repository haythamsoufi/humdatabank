/**
 * Dynamic rows attach to the matrix container, not the first node that reuses its field id.
 */
import { describe, it, expect, afterEach } from 'vitest';

import { matrixDynamicRowsMixin } from '../../../app/static/js/forms/modules/matrix/dynamic-rows.js';

function handler() {
    return Object.assign({}, matrixDynamicRowsMixin, {
        matrices: new Map(),
        _registerMatrixFromDom(container, fieldId) {
            if (!container?.classList?.contains('matrix-container')) return null;
            const info = {
                container,
                config: { columns: [{ name: 'm1', type: 'number' }], show_row_totals: false },
            };
            this.matrices.set(String(fieldId), info);
            return info;
        },
        extractRowId: (_rowData, _label, rowId) => rowId,
        _emergencyRowAlreadyPresent: () => false,
        getColumnDisplayName: (column) => column.name,
        _canEditMatrix: () => false,
        _applyMatrixInputEditability: () => {},
        calculateMatrixTotals: () => {},
        scheduleVariableResolution: () => {},
        _lockMatrixContainerIfReadOnly: () => {},
        _getMatrixDataRowInsertBefore: () => null,
        _ensureTotalsRowAtTop: () => {},
    });
}

describe('matrix container lookup', () => {
    afterEach(() => {
        document.body.innerHTML = '';
    });

    it('adds the row to the matching matrix when another node shares the field id', () => {
        document.body.innerHTML = `
            <span data-field-id="12"></span>
            <div class="matrix-container" data-field-id="12__slice">
                <table><tbody id="matrix-tbody-12"></tbody></table>
            </div>
            <div class="matrix-container" id="overall" data-field-id="12">
                <select data-field-id="12"></select>
                <table><tbody id="matrix-tbody-12"></tbody></table>
            </div>
        `;
        const rows = handler();
        expect(rows.addDynamicRow('12', 'Country', { id: 'r1' }, 'r1')).toBe(true);
        expect(document.getElementById('overall').querySelectorAll('tr.matrix-data-row')).toHaveLength(1);
        expect(document.querySelector('[data-field-id="12__slice"]').querySelectorAll('tr.matrix-data-row')).toHaveLength(0);

        expect(rows.addDynamicRow('12__slice', 'Slice', { id: 'r2' }, 'r2')).toBe(true);
        expect(document.querySelector('[data-field-id="12__slice"]').querySelectorAll('tr.matrix-data-row')).toHaveLength(1);
        expect(document.getElementById('overall').querySelectorAll('tr.matrix-data-row')).toHaveLength(1);
    });
});
