/**
 * Rows added in the entry form ("Add row") and text / dropdown matrix columns.
 * Storage: "<rowId>_<column>" cells + "row_label|<rowId>" names; ids are generated.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('../../../app/static/js/forms/modules/debug.js', () => ({
  debugLog: vi.fn(),
  debugError: vi.fn(),
  debugWarn: vi.fn(),
}));

const USER_ROWS = '../../../app/static/js/forms/modules/matrix/user-rows.js';
const CALC = '../../../app/static/js/forms/modules/matrix/calculation.js';

const ROW_A = 'u0loyw3v28iiii';
const ROW_B = 'u0loyw3v293333';

const CONFIG = {
  row_mode: 'manual',
  allow_user_rows: true,
  rows: [],
  show_row_totals: false,
  show_column_totals: false,
  columns: [
    { name: 'name', type: 'text' },
    { name: 'type', type: 'select', options: ['NGO', 'Government'] },
  ],
};

function decodeHiddenPayload(value) {
  if (!value) return {};
  const json = value.startsWith('b64:') ? decodeURIComponent(escape(atob(value.slice(4)))) : value;
  return JSON.parse(json);
}

describe('user row helpers', () => {
  it('generates ids that sort in creation order, even on a slow clock', async () => {
    const { generateUserRowId, MATRIX_USER_ROW_ID_RE } = await import(USER_ROWS);
    const first = generateUserRowId([], 1700000000000, () => 0.5);
    const second = generateUserRowId([first], 1700000000000, () => 0.1);
    const third = generateUserRowId([first, second], 1600000000000, () => 0.9);
    expect(MATRIX_USER_ROW_ID_RE.test(first)).toBe(true);
    expect(first < second && second < third).toBe(true);
  });

  it('extracts added rows from saved data in id order, skipping fixed rows', async () => {
    const { __extractMatrixUserRows } = await import(USER_ROWS);
    const config = { ...CONFIG, columns: [...CONFIG.columns, { name: 'n', type: 'number_whole' }] };
    const data = {
      [`${ROW_B}_name`]: 'Second',
      [`row_label|${ROW_A}`]: 'Partner 1',
      'Fixed_n': 3,
      'Old label_n': 1,
      'col_header|n': 'x',
    };
    expect(__extractMatrixUserRows(data, config, ['Fixed'])).toEqual([
      { id: ROW_A, label: 'Partner 1' },
      { id: ROW_B, label: '' },
    ]);
  });

  it('drops empty rows and keeps a name key for rows with values', async () => {
    const { __finalizeUserRowLabels } = await import(USER_ROWS);
    const data = { [`${ROW_B}_name`]: 'value', [`row_label|${ROW_A}`]: '' };
    __finalizeUserRowLabels(data, CONFIG, [{ id: ROW_A, label: '' }, { id: ROW_B, label: '' }]);
    expect(data).toEqual({ [`${ROW_B}_name`]: 'value', [`row_label|${ROW_B}`]: '' });
  });

  it('keeps text and dropdown columns out of totals and formulas', async () => {
    const { columnCountsTowardRowTotal, cellFormulaInput, matrixHasNumericColumns, evaluateMatrixRow } = await import(CALC);
    expect(columnCountsTowardRowTotal({ type: 'text' })).toBe(false);
    expect(columnCountsTowardRowTotal({ type: 'select' })).toBe(false);
    expect(cellFormulaInput('12', 'text')).not.toBe(12);
    expect(matrixHasNumericColumns(CONFIG.columns)).toBe(false);
    const result = evaluateMatrixRow([
      { name: 'a', type: 'text' },
      { name: 'b', type: 'number_whole' },
      { name: 'c', type: 'calculated', calculation: { operation: 'sum', sources: ['a', 'b'] } },
    ], { a: '12', b: 3 });
    expect(result.c.value).toBe(3);
  });
});

describe('matrixHandler with added rows', () => {
  let matrixHandler;

  beforeEach(async () => {
    document.body.innerHTML = `
      <form id="focalDataEntryForm">
        <div class="matrix-container" data-field-id="77" data-can-edit="true"
             data-user-row-label-placeholder="Row label" data-user-row-remove-title="Remove row">
          <table><tbody id="matrix-tbody-77"></tbody></table>
          <div class="matrix-user-rows-actions"><button type="button" class="matrix-add-user-row-btn">Add row</button></div>
          <input type="hidden" name="field_value[77]" id="matrix-data-77" value="">
        </div>
      </form>
    `;
    ({ matrixHandler } = await import('../../../app/static/js/forms/modules/matrix-handler.js'));
    const container = document.querySelector('.matrix-container');
    matrixHandler.matrices.set('77', {
      container,
      config: JSON.parse(JSON.stringify(CONFIG)),
      data: {
        [`${ROW_B}_name`]: 'Second partner',
        [`row_label|${ROW_A}`]: 'Partner 1',
        [`${ROW_A}_type`]: 'NGO',
      },
      hiddenField: container.querySelector('input[type="hidden"]'),
      lookupRefs: {},
    });
  });

  afterEach(() => {
    matrixHandler.matrices.clear();
    document.body.innerHTML = '';
  });

  function rows() {
    return Array.from(document.querySelectorAll('tr.matrix-user-row'));
  }

  it('restores added rows in creation order with their names and string values', () => {
    matrixHandler.restoreUserRows('77');
    matrixHandler.restoreStaticMatrixValues('77');

    expect(rows().map((tr) => tr.getAttribute('data-row-id'))).toEqual([ROW_A, ROW_B]);
    expect(rows()[0].querySelector('.matrix-user-row-label-input').value).toBe('Partner 1');
    expect(rows()[0].querySelector('select[data-cell-key]').value).toBe('NGO');
    expect(rows()[1].querySelector('input[data-column-type="text"]').value).toBe('Second partner');
  });

  it('adds a row, stores its name under the generated id and text as a string', () => {
    matrixHandler.restoreUserRows('77');
    const rowId = matrixHandler.addUserRow('77', { focus: false });
    const row = rows().pop();
    expect(row.getAttribute('data-row-id')).toBe(rowId);
    expect(rowId > ROW_B).toBe(true);

    const label = row.querySelector('.matrix-user-row-label-input');
    label.value = 'Third';
    matrixHandler.handleUserRowLabelInput(label);

    const text = row.querySelector('input[data-column-type="text"]');
    text.value = '0042';
    matrixHandler.handleMatrixTextCellInput(text);

    // Renaming never changes the row id.
    label.value = 'Third (renamed)';
    matrixHandler.handleUserRowLabelInput(label);

    const saved = decodeHiddenPayload(document.getElementById('matrix-data-77').value);
    expect(saved[`row_label|${rowId}`]).toBe('Third (renamed)');
    expect(saved[`${rowId}_name`]).toBe('0042');
  });

  it('drops an added row that stays empty when the form is collected', () => {
    matrixHandler.restoreUserRows('77');
    const emptyId = matrixHandler.addUserRow('77', { focus: false });
    matrixHandler.collectMatrixData();
    const saved = decodeHiddenPayload(document.getElementById('matrix-data-77').value);
    expect(Object.keys(saved).some((key) => key.includes(emptyId))).toBe(false);
    expect(saved[`row_label|${ROW_A}`]).toBe('Partner 1');
    // A row with values but no name keeps an (empty) name key.
    expect(saved[`row_label|${ROW_B}`]).toBe('');
  });
});
