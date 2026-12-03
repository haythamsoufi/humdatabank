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

  it('only treats generated ids as added rows', async () => {
    const { __extractMatrixUserRows } = await import(USER_ROWS);
    const data = { [`row_label|${ROW_A}`]: 'Partner 1', 'row_label|crafted': 'x', 'row_label|U0LOYW3V28IIII': 'x' };
    expect(__extractMatrixUserRows(data, CONFIG, [])).toEqual([{ id: ROW_A, label: 'Partner 1' }]);
  });

  it('names unnamed rows by position and reads the row limit', async () => {
    const { __userRowAccessibleName, __userRowsMax } = await import(USER_ROWS);
    expect(__userRowAccessibleName('  ', 3, 'Row {n}')).toBe('Row 3');
    expect(__userRowAccessibleName('', 2, 'Ligne {n}')).toBe('Ligne 2');
    expect(__userRowAccessibleName(' Partner ', 2, 'Row {n}')).toBe('Partner');
    const el = document.createElement('div');
    expect(__userRowsMax(el)).toBe(200);
    el.setAttribute('data-user-rows-max', '5');
    expect(__userRowsMax(el)).toBe(5);
  });

  it('reads config flags the same way as the server', async () => {
    const { __strictConfigFlag, __matrixAllowsUserRows } = await import('../../../app/static/js/forms/modules/matrix/formatting.js');
    [true, 1, 'true', ' YES ', 'on', '1', 'y'].forEach((v) => expect(__strictConfigFlag(v)).toBe(true));
    [false, 0, 2, 'false', 'no', '', null, undefined, {}, [1]].forEach((v) => expect(__strictConfigFlag(v)).toBe(false));
    expect(__matrixAllowsUserRows({ row_mode: 'manual', allow_user_rows: 'false' })).toBe(false);
    expect(__matrixAllowsUserRows({ row_mode: 'hybrid', allow_user_rows: true })).toBe(false);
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
    expect(rows()[1].querySelector('[data-column-type="text"]').value).toBe('Second partner');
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

    const text = row.querySelector('[data-column-type="text"]');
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


describe('required matrix columns', () => {
  const VALIDATION = '../../../app/static/js/forms/modules/matrix/validation.js';
  const REQUIRED_CONFIG = {
    columns: [
      { name: 'name', type: 'text', required: true },
      { name: 'type', type: 'select', options: ['NGO'] },
      { name: 'amount', type: 'number_decimal', required: 'true' },
      { name: 'calc', type: 'calculated', required: true },
      { name: 'lookup', type: 'number_whole', is_variable: true, required: true },
    ],
  };

  function table(rowsHtml) {
    document.body.innerHTML = `<div class="matrix-container"><table><tbody>${rowsHtml}</tbody></table></div>`;
    return document.querySelector('.matrix-container');
  }

  function row(id, { label = null, name = '', type = '', amount = '', calc = '', lookup = '', disabledAmount = false } = {}) {
    const labelInput = label === null ? '' : `<input class="matrix-user-row-label-input" value="${label}">`;
    return `<tr class="matrix-data-row" data-row-id="${id}"><td>${labelInput}</td>
      <td><textarea data-cell-key="${id}_name" data-column="name">${name}</textarea></td>
      <td><select data-cell-key="${id}_type" data-column="type"><option value=""></option><option value="NGO"${type ? ' selected' : ''}>NGO</option></select></td>
      <td><input data-cell-key="${id}_amount" data-column="amount" value="${amount}"${disabledAmount ? ' disabled' : ''}></td>
      <td><input data-cell-key="${id}_calc" data-column="calc" value="${calc}" disabled></td>
      <td><input data-cell-key="${id}_lookup" data-column="lookup" value="${lookup}"></td>
      <td><input data-is-row-total="true" data-cell-key="${id}_Total" data-column="Total" value="9"></td></tr>`;
  }

  it('lists the required columns a person fills in', async () => {
    const { __requiredMatrixColumnNames } = await import(VALIDATION);
    expect(__requiredMatrixColumnNames(REQUIRED_CONFIG)).toEqual(['name', 'amount']);
  });

  it('ignores empty rows, including the blank start row and form-filled values', async () => {
    const { __matrixRequiredColumnGaps } = await import(VALIDATION);
    const container = table(row(ROW_A, { label: '' }) + row('Fixed', { calc: '0', lookup: '7' }));
    expect(__matrixRequiredColumnGaps(container, REQUIRED_CONFIG)).toEqual([]);
  });

  it('flags required cells in every row that has data', async () => {
    const { __matrixRequiredColumnGaps } = await import(VALIDATION);
    const container = table(
      row(ROW_A, { label: '', name: 'Red Cross X', amount: '0' })
      + row(ROW_B, { label: '', type: 'NGO' })
      + row('u0loyw3v2awwww', { label: 'Partner 3', amount: '5', disabledAmount: true }),
    );
    const gaps = __matrixRequiredColumnGaps(container, REQUIRED_CONFIG).map((el) => el.getAttribute('data-cell-key'));
    expect(gaps).toEqual([`${ROW_B}_name`, `${ROW_B}_amount`, 'u0loyw3v2awwww_name']);
  });
});

describe('added rows: names, limits and focus', () => {
  let matrixHandler;

  beforeEach(async () => {
    document.body.innerHTML = `
      <form id="focalDataEntryForm">
        <div class="matrix-container" data-field-id="78" data-can-edit="true" data-user-rows-max="3"
             data-user-row-numbered="Row {n}" data-user-row-remove-title="Remove row">
          <table><tbody id="matrix-tbody-78"></tbody></table>
          <div class="matrix-user-rows-actions"><button type="button" class="matrix-add-user-row-btn">Add row</button></div>
          <input type="hidden" name="field_value[78]" id="matrix-data-78" value="">
        </div>
      </form>
    `;
    ({ matrixHandler } = await import('../../../app/static/js/forms/modules/matrix-handler.js'));
    const container = document.querySelector('.matrix-container');
    matrixHandler.matrices.set('78', {
      container,
      config: JSON.parse(JSON.stringify({ ...CONFIG, start_with_row: 'false' })),
      data: { [`row_label|${ROW_A}`]: 'Partner 1', [`${ROW_B}_name`]: 'Second partner' },
      hiddenField: container.querySelector('input[type="hidden"]'),
      lookupRefs: {},
    });
  });

  afterEach(() => {
    matrixHandler.matrices.clear();
    document.body.innerHTML = '';
  });

  const userRows = () => Array.from(document.querySelectorAll('tr.matrix-user-row'));

  it('gives unnamed rows an accessible name by position', () => {
    matrixHandler.restoreUserRows('78');
    const [first, second] = userRows();
    expect(first.querySelector('.remove-matrix-row-btn').getAttribute('aria-label')).toBe('Remove row: Partner 1');
    expect(second.querySelector('.remove-matrix-row-btn').getAttribute('aria-label')).toBe('Remove row: Row 2');
    expect(second.querySelector('[data-column-type="text"]').getAttribute('aria-label')).toContain('Row 2');

    const label = second.querySelector('.matrix-user-row-label-input');
    label.value = 'Renamed';
    matrixHandler.handleUserRowLabelInput(label);
    expect(second.querySelector('.remove-matrix-row-btn').getAttribute('aria-label')).toBe('Remove row: Renamed');
  });

  it('does not add a start row for a "false" string and stops at the row limit', () => {
    matrixHandler.restoreUserRows('78');
    expect(userRows()).toHaveLength(2);
    const button = document.querySelector('.matrix-add-user-row-btn');
    expect(button.disabled).toBe(false);
    expect(matrixHandler.addUserRow('78', { focus: false })).toBeTruthy();
    expect(button.disabled).toBe(true);
    expect(matrixHandler.addUserRow('78', { focus: false })).toBeNull();
    expect(userRows()).toHaveLength(3);
  });

  it('moves focus to the next row when an added row is removed', async () => {
    matrixHandler.restoreUserRows('78');
    const emptyId = matrixHandler.addUserRow('78', { focus: false });
    // Move the empty row between the two others: removing it should focus the next row.
    const tbody = document.getElementById('matrix-tbody-78');
    const empty = tbody.querySelector(`tr[data-row-id="${emptyId}"]`);
    tbody.insertBefore(empty, userRows()[1]);
    matrixHandler.handleRemoveRowClick(empty.querySelector('.remove-matrix-row-btn'));
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(document.querySelector(`tr[data-row-id="${emptyId}"]`)).toBeNull();
    expect(document.activeElement).toBe(userRows()[1].querySelector('.matrix-user-row-label-input'));
    // Removing frees a slot again.
    expect(document.querySelector('.matrix-add-user-row-btn').disabled).toBe(false);
  });
});
