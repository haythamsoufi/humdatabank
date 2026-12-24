/**
 * Unit tests for submit-time validation in form-validation.js.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

vi.mock('../../../app/static/js/forms/modules/debug.js', () => ({
  debugLog: vi.fn(),
  debugWarn: vi.fn(),
}));

vi.mock('../../../app/static/js/forms/modules/sidebar-collapse.js', () => ({
  closeEntryFormMobileNav: vi.fn(),
}));

const BRANCHES_LT_UNITS = JSON.stringify({
  logic: 'AND',
  conditions: [{ condition_type: 'less_than', item_id: 30, value_field_id: 31 }],
});

function mountForm(innerHtml = '') {
  document.body.innerHTML = `
    <form id="focalDataEntryForm">
      ${innerHtml}
      <button type="submit" name="action" value="save">Save</button>
      <button type="submit" name="action" value="submit">Submit</button>
    </form>`;
}

function requiredBlock({ itemId = '10', value = '', extraClass = '', extraAttrs = '', extraInputs = '' } = {}) {
  return `
    <div data-required="true" class="form-item-block ${extraClass}" data-item-id="${itemId}" ${extraAttrs}>
      <label>People reached <span class="text-red-500">*</span></label>
      <input id="field-${itemId}" name="field_value[${itemId}]" required value="${value}">
      ${extraInputs}
    </div>`;
}

function conditionFields({ branchesValue = '', unitsValue = '' } = {}) {
  return `
    <div class="form-item-block" data-item-id="question_30"
         data-validation-condition='${BRANCHES_LT_UNITS}'
         data-validation-message="Branches must be less than local units">
      <label>Branches</label>
      <input id="field-question_30" name="field_value[30]" type="number" value="${branchesValue}">
    </div>
    <div class="form-item-block" data-item-id="question_31">
      <label>Local units</label>
      <input id="field-question_31" name="field_value[31]" type="number" value="${unitsValue}">
    </div>`;
}

async function loadValidator() {
  vi.resetModules();
  delete window.formValidator;
  const mod = await import('../../../app/static/js/forms/modules/form-validation.js');
  return mod;
}

async function createValidator(innerHtml = '') {
  mountForm(innerHtml);
  const { FormValidator } = await loadValidator();
  return new FormValidator();
}

function dispatchFormSubmit(submitter) {
  const form = document.getElementById('focalDataEntryForm');
  const event = new SubmitEvent('submit', {
    bubbles: true,
    cancelable: true,
    submitter,
  });
  if (submitter && event.submitter !== submitter) {
    Object.defineProperty(event, 'submitter', { value: submitter, configurable: true });
  }
  form.dispatchEvent(event);
  return event;
}

function errorTypes(validator) {
  return validator.errors.map((e) => e.type);
}

describe('form-validation', () => {
  beforeEach(() => {
    window.t = (k) => k;
  });

  afterEach(() => {
    document.body.innerHTML = '';
    delete window.t;
    delete window.formValidator;
    delete window.matrixHandler;
    delete window.FormSubmitGuard;
    delete window.debugValidation;
    delete window.validateForm;
    delete window.checkFormValidation;
    delete window.collectHiddenFieldsForSubmission;
    delete window.showFlashMessage;
  });

  it('validateForm returns true when the form has no required fields', async () => {
    const validator = await createValidator('');
    expect(validator.validateForm()).toBe(true);
    expect(validator.errors).toEqual([]);
  });

  it('reports a required error for an empty required form-item-block', async () => {
    const validator = await createValidator(requiredBlock({ value: '' }));
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('required');
    expect(validator.errors.length).toBeGreaterThan(0);
  });

  it('accepts a filled required form-item-block', async () => {
    const validator = await createValidator(requiredBlock({ value: '42' }));
    expect(validator.validateForm()).toBe(true);
    expect(validator.errors).toEqual([]);
  });

  it('treats number 0 as a filled required value', async () => {
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="10">
        <label>Count <span class="text-red-500">*</span></label>
        <input id="field-10" name="field_value[10]" type="number" required value="0">
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(validator.errors).toEqual([]);
  });

  it('accepts a required yes/no field when a yes/no checkbox is checked', async () => {
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="15">
        <label>Ready <span class="text-red-500">*</span></label>
        <input type="checkbox" name="field_value[15]" value="yes" checked>
        <input type="checkbox" name="field_value[15]" value="no">
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(validator.errors).toEqual([]);
  });

  it('skips a required field hidden by relevance-hidden', async () => {
    const validator = await createValidator(
      requiredBlock({ itemId: '11', extraClass: 'relevance-hidden' }),
    );
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('required');
  });

  it('skips a bare required input inside a relevance-hidden ancestor', async () => {
    const validator = await createValidator(`
      <div data-section-type="repeat" class="relevance-hidden">
        <div class="space-y-6">
          <input name="repeat_template_name" required>
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('required');
  });

  it('skips a required field inside a hidden layout wrapper', async () => {
    const validator = await createValidator(`
      <div class="flex-shrink-0 min-w-0 hidden">
        ${requiredBlock({ itemId: '11' })}
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('required');
  });

  it('still validates required fields on a paginated display:none section', async () => {
    const validator = await createValidator(`
      <div id="sections-container" data-is-paginated="true">
        <div data-section-type="standard" data-page-number="2" style="display:none">
          ${requiredBlock({ itemId: '20', value: '' })}
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('required');
  });

  it('treats a checked data-not-available checkbox as answered', async () => {
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="12">
        <label>Ind <span class="text-red-500">*</span></label>
        <input name="indicator_12_total_value" required>
        <input type="checkbox" name="indicator_12_data_not_available" checked>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('required');
  });

  it('treats a checked not-applicable checkbox as answered', async () => {
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="12">
        <label>Ind <span class="text-red-500">*</span></label>
        <input name="indicator_12_total_value" required>
        <input type="checkbox" name="indicator_12_not_applicable" checked>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('required');
  });

  it('rejects a percentage over 100 when allow_over_100 is false', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" name="pct" value="150"
               data-field-config='{"allow_over_100":false}'>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('percentage_max_validation');
  });

  it('accepts a percentage of 80', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" name="pct" value="80"
               data-field-config='{"allow_over_100":false}'>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('percentage_max_validation');
  });

  it('accepts a percentage over 100 when allow_over_100 is true', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" name="pct" value="150"
               data-field-config='{"allow_over_100":true}'>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('percentage_max_validation');
  });

  it('accepts a percentage over 100 when allow_over_100 is 1 or "true"', async () => {
    const asOne = await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" name="pct" value="150"
               data-field-config='{"allow_over_100":1}'>
      </div>`);
    expect(asOne.validateForm()).toBe(true);

    const asString = await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" name="pct" value="150"
               data-field-config='{"allow_over_100":"true"}'>
      </div>`);
    expect(asString.validateForm()).toBe(true);
  });

  // Regression test: numeric-formatting.js renders data-numeric="true" inputs with
  // thousands separators once the value reaches four digits (e.g. "1,500"). A bare
  // parseFloat("1,500") used to stop at the comma and return 1, silently letting an
  // over-100% value through instead of flagging it.
  it('rejects a comma-formatted percentage over 100 (data-numeric="true")', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" data-numeric="true" name="pct" value="1,500"
               data-field-config='{"allow_over_100":false}'>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('percentage_max_validation');
  });

  it('skips hidden and disabled percentage fields', async () => {
    const validator = await createValidator(`
      <div class="form-item-block relevance-hidden" data-item-id="13">
        <input data-field-type="percentage" name="pct_hidden" value="150"
               data-field-config='{"allow_over_100":false}'>
      </div>
      <div class="form-item-block" data-item-id="14">
        <input data-field-type="percentage" name="pct_disabled" value="150" disabled
               data-field-config='{"allow_over_100":false}'>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('percentage_max_validation');
  });

  it('warns when a percentage looks like a 0-1 fraction but still allows submit', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" id="field-pct" name="pct" value="0.2"
               data-field-config='{"allow_over_100":false}'>
      </div>`);
    const warning = document.getElementById('warning-field-pct');
    expect(warning).toBeTruthy();
    expect(warning.style.display).not.toBe('none');
    expect(warning.textContent).toContain('0.2%');
    expect(warning.textContent).toContain('20%');
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('percentage_max_validation');
  });

  it('does not warn for 0, 1, or typical whole percents', async () => {
    for (const value of ['0', '1', '20', '80']) {
      await createValidator(`
        <div class="form-item-block" data-item-id="13">
          <input data-field-type="percentage" id="field-pct" name="pct" value="${value}"
                 data-field-config='{"allow_over_100":false}'>
        </div>`);
      const warning = document.getElementById('warning-field-pct');
      expect(!warning || warning.style.display === 'none').toBe(true);
    }
  });

  it('clears the fraction warning when the value is corrected to a whole percent', async () => {
    await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" id="field-pct" name="pct" value="0.2"
               data-field-config='{"allow_over_100":false}'>
      </div>`);
    const field = document.getElementById('field-pct');
    expect(document.getElementById('warning-field-pct').style.display).not.toBe('none');
    field.value = '20';
    field.dispatchEvent(new Event('input', { bubbles: true }));
    expect(document.getElementById('warning-field-pct').style.display).toBe('none');
  });

  it('sets percentage input step and a screen-reader hint without placeholder or tooltip', async () => {
    await createValidator(`
      <div class="form-item-block" data-item-id="13">
        <input data-field-type="percentage" id="field-pct" name="pct">
      </div>`);
    const field = document.getElementById('field-pct');
    expect(field.getAttribute('placeholder')).toBeNull();
    expect(field.getAttribute('title')).toBeNull();
    expect(field.getAttribute('step')).toBe('any');
    expect(field.getAttribute('inputmode')).toBe('decimal');
    expect(field.getAttribute('aria-describedby')).toContain('percentage-entry-hint');
    expect(document.getElementById('percentage-entry-hint')).toBeTruthy();
  });

  it('reports validation_condition with the custom message when greater/less-than fails', async () => {
    const validator = await createValidator(conditionFields({ branchesValue: '100', unitsValue: '50' }));
    expect(validator.validateForm()).toBe(false);
    const conditionErrors = validator.errors.filter((e) => e.type === 'validation_condition');
    expect(conditionErrors).toHaveLength(1);
    expect(conditionErrors[0].message).toBe('Branches must be less than local units');
  });

  it('skips a validation condition when the field itself is empty', async () => {
    const validator = await createValidator(conditionFields({ branchesValue: '', unitsValue: '50' }));
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('validation_condition');
  });

  it('skips a validation condition when the value_field_id target is empty', async () => {
    const validator = await createValidator(conditionFields({ branchesValue: '100', unitsValue: '' }));
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('validation_condition');
  });

  // Entry form uses data-item-id="961" (bare), not question_961. evaluateConditions
  // used to rewrite the id to question_961, read null for both sides, and flag a
  // violation even when 500 < 1200.
  it('does not flag validation_condition for entry-form bare numeric item ids', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="963"
           data-validation-condition='${JSON.stringify({
             logic: 'AND',
             conditions: [{ condition_type: 'greater_than', item_id: '963', value_field_id: 961 }],
           })}'
           data-validation-message="Field 963 must be greater than field 961">
        <input name="indicator_963_total_value" value="1200">
      </div>
      <div class="form-item-block" data-item-id="961"
           data-validation-condition='${JSON.stringify({
             logic: 'AND',
             conditions: [{ condition_type: 'less_than', item_id: '961', value_field_id: 963 }],
           })}'
           data-validation-message="Field 961 must be less than field 963">
        <input name="indicator_961_total_value" value="500">
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('validation_condition');
  });

  // Regression test for the reported bug: field 963 ("greater_than" value_field_id 961)
  // holds a comma-formatted value (data-numeric="true", set by numeric-formatting.js once
  // a number reaches four digits). A bare parseFloat("1,200") used to truncate to 1, so
  // 1200 was never seen as greater_than 500 and the rule appeared violated even though it
  // wasn't.
  it('does not flag validation_condition when the compared value is comma-formatted', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="963"
           data-validation-condition='${JSON.stringify({
             logic: 'AND',
             conditions: [{ condition_type: 'greater_than', item_id: 963, value_field_id: 961 }],
           })}'
           data-validation-message="Field 963 must be greater than field 961">
        <input id="field-963" name="indicator_963_total_value" type="text" data-numeric="true" value="1,200">
      </div>
      <div class="form-item-block" data-item-id="961">
        <input id="field-961" name="indicator_961_total_value" type="number" value="500">
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('validation_condition');
  });

  it('does not preventDefault on save submit', async () => {
    const validator = await createValidator(requiredBlock({ value: '' }));
    const saveBtn = document.querySelector('button[name="action"][value="save"]');
    const event = dispatchFormSubmit(saveBtn);
    expect(event.defaultPrevented).toBe(false);
    expect(validator.errors).toEqual([]);
  });

  it('preventDefault on submit when a required field is empty', async () => {
    window.showFlashMessage = vi.fn();
    const validator = await createValidator(requiredBlock({ value: '' }));
    const submitBtn = document.querySelector('button[name="action"][value="submit"]');
    const event = dispatchFormSubmit(submitBtn);
    expect(event.defaultPrevented).toBe(true);
    expect(errorTypes(validator)).toContain('required');
    expect(validator.errors.length).toBeGreaterThan(0);
  });

  it('runs validation for an unknown action and preventDefault on failure', async () => {
    window.showFlashMessage = vi.fn();
    const validator = await createValidator(requiredBlock({ value: '' }));
    const event = dispatchFormSubmit(null);
    expect(event.defaultPrevented).toBe(true);
    expect(errorTypes(validator)).toContain('required');
  });

  it('reports repeat_empty when a visible required template has no entries', async () => {
    const validator = await createValidator(`
      <div id="section-container-5" data-section-type="repeat">
        <h3>Locations</h3>
        <div class="space-y-6">
          <input name="template_field" required>
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('repeat_empty');
  });

  it('reports repeat_required when a repeat entry has an empty required field', async () => {
    const validator = await createValidator(`
      <div id="section-container-5" data-section-type="repeat">
        <h3>Locations</h3>
        <div class="repeat-entry">
          <input name="repeat_5_1_name" required value="">
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('repeat_required');
  });

  // Entry form inputs carry no `required` attribute; the item block says so.
  const requiredQuestion = (value = '', attrs = '') => `
    <div class="form-item-block" data-item-id="80" data-required="true" ${attrs}>
      <label>Branch name</label>
      <input type="text" name="repeat_5_1_name" value="${value}">
    </div>`;

  it('reads "required" from the item block, not from the asterisk', async () => {
    const validator = await createValidator(`
      ${requiredQuestion()}
      <div class="form-item-block" data-item-id="81">
        <label>Optional <span class="text-red-500">*</span></label>
        <input type="text" name="field_value[81]" value="">
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(validator.errors.map((e) => e.message)).toEqual(['Branch name is required']);
  });

  it('reports a missing answer in a repeat entry once, with the entry number', async () => {
    const validator = await createValidator(`
      <div id="section-container-5" data-section-type="repeat">
        <h3>Locations</h3>
        <div class="repeat-entry">${requiredQuestion('North')}</div>
        <div class="repeat-entry">${requiredQuestion('')}</div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(validator.errors.map((e) => e.message)).toEqual(['Locations: Branch name is required in entry 2']);
  });

  it('needs an entry when a repeat section has required questions and none was added', async () => {
    const validator = await createValidator(`
      <div id="section-container-5" data-section-type="repeat">
        <h3>Locations</h3>
        <div class="space-y-6">${requiredQuestion()}</div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('repeat_empty');
  });

  it('checks a title question through the select shown in the entry header', async () => {
    const entry = (value) => `
      <div id="section-container-5" data-section-type="repeat">
        <div class="repeat-entry">
          <select data-field-item-id="80"><option value="">Pick</option>
            <option value="North" ${value ? 'selected' : ''}>North</option></select>
          ${requiredQuestion('', 'data-repeat-entry-title-field="true" style="display:none"')}
        </div>
      </div>`;
    const empty = await createValidator(entry(''));
    expect(empty.validateForm()).toBe(false);
    expect(errorTypes(empty)).toEqual(['repeat_required']);

    const chosen = await createValidator(entry('North'));
    expect(chosen.validateForm()).toBe(true);
  });

  it('rejects non-numeric indirect reach and accepts a numeric value', async () => {
    const invalid = await createValidator(`
      <div class="form-item-block" data-item-id="40">
        <label>Indirect reach</label>
        <input name="indicator_40_indirect_reach" value="abc">
      </div>`);
    expect(invalid.validateForm()).toBe(false);
    expect(errorTypes(invalid)).toContain('indirect_reach_validation');

    const valid = await createValidator(`
      <div class="form-item-block" data-item-id="40">
        <label>Indirect reach</label>
        <input name="indicator_40_indirect_reach" value="42">
      </div>`);
    expect(valid.validateForm()).toBe(true);
    expect(errorTypes(valid)).not.toContain('indirect_reach_validation');
  });

  // Regression test: indirect reach counts are frequently >= 1000, so numeric-formatting.js
  // renders the input's value with thousands separators (data-numeric="true", e.g. "1,200").
  // `isNaN("1,200")` is true (Number() rejects grouping separators), so this used to reject a
  // perfectly valid reach count as "not a valid number".
  it('accepts a comma-formatted (data-numeric) indirect reach value', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="40">
        <label>Indirect reach</label>
        <input name="indicator_40_indirect_reach" data-numeric="true" value="1,200">
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('indirect_reach_validation');
  });

  it('skips a direct required field inside a modal dialog', async () => {
    const validator = await createValidator(`
      <div role="dialog">
        <input name="modal_field" required>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('required');
  });

  it('accepts a required matrix whose cells were converted to data-numeric text inputs', async () => {
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="50">
        <label>People reached <span class="text-red-500">*</span></label>
        <div class="matrix-container" data-field-id="50">
          <input type="text" data-numeric="true" data-cell-key="Male_m1_actual" value="1">
          <input type="hidden" name="field_value[50]" value="">
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('required');
  });

  it('accepts a required matrix whose hidden field is b64-encoded JSON', async () => {
    const payload = 'b64:' + btoa(JSON.stringify({ Male_m1_actual: 1 }));
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="51">
        <label>People reached <span class="text-red-500">*</span></label>
        <div class="matrix-container" data-field-id="51">
          <input type="text" data-numeric="true" data-cell-key="Male_m1_actual" value="">
          <input type="hidden" name="field_value[51]" value="${payload}">
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(true);
    expect(errorTypes(validator)).not.toContain('required');
  });

  it('still flags an empty required matrix', async () => {
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="52">
        <label>People reached <span class="text-red-500">*</span></label>
        <div class="matrix-container" data-field-id="52">
          <input type="text" data-numeric="true" data-cell-key="Male_m1_actual" value="">
          <input type="hidden" name="field_value[52]" value="">
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('required');
  });

  // The shape matrix_table.html posts: the inner matrix_config, with no is_required in it.
  const TEMPLATE_MATRIX_CONFIG = JSON.stringify({
    type: 'matrix',
    rows: ['Male'],
    columns: [{ name: 'Planned', type: 'number' }],
  });

  function requiredMatrixBlock(payload = '') {
    return `
      <div data-required="true" class="form-item-block" data-item-id="52">
        <label>People reached <span class="text-red-500">*</span></label>
        <div class="matrix-container disaggregation-inputs" data-field-id="52"
             data-matrix-config='${TEMPLATE_MATRIX_CONFIG}'>
          <input type="text" data-numeric="true" data-cell-key="Male_Planned" value="">
          <input type="text" class="row-total-input" data-numeric="true" data-is-row-total="true" value="0">
          <input type="hidden" name="field_value[52]" value='${payload}'>
        </div>
      </div>`;
  }

  async function createMatrixValidator(payload) {
    const validator = await createValidator(requiredMatrixBlock(payload));
    const { matrixHandler } = await import('../../../app/static/js/forms/modules/matrix-handler.js');
    matrixHandler.matrices.clear();
    matrixHandler._registerMatrixFromDom(document.querySelector('.matrix-container'));
    return validator;
  }

  it('reports an empty required matrix once, even when a computed total shows 0', async () => {
    const validator = await createMatrixValidator('');
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toEqual(['required']);
  });

  it('accepts a required matrix whose posted data holds a value', async () => {
    const validator = await createMatrixValidator('{"Male_Planned": 3}');
    expect(validator.validateForm()).toBe(true);
  });

  it('clears the required flag once a matrix cell without name or id is filled in', async () => {
    const validator = await createMatrixValidator('');
    expect(validator.validateForm()).toBe(false);
    validator.displayErrors();
    const block = document.querySelector('.form-item-block[data-item-id="52"]');
    const cell = block.querySelector('input[data-cell-key]');
    expect(block.classList.contains('border-red-500')).toBe(true);

    cell.value = '7';
    cell.dispatchEvent(new Event('input', { bubbles: true }));

    expect(block.classList.contains('border-red-500')).toBe(false);
    expect(block.querySelector('#error-field-52').style.display).toBe('none');
    expect(cell.classList.contains('border-red-500')).toBe(false);
    expect(validator.errors).toEqual([]);
  });

  it('keeps matrix error messages on the item that failed, even when cell keys repeat', async () => {
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="60">
        <label>First matrix <span class="text-red-500">*</span></label>
        <div class="matrix-container" data-field-id="60">
          <input type="text" data-numeric="true" data-cell-key="Male_m1_actual" value="">
        </div>
      </div>
      <div data-required="true" class="form-item-block" data-item-id="61">
        <label>Second matrix <span class="text-red-500">*</span></label>
        <div class="matrix-container" data-field-id="61">
          <input type="text" data-numeric="true" data-cell-key="Male_m1_actual" value="">
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    validator.displayErrors();
    const first = document.querySelector('.form-item-block[data-item-id="60"]');
    const second = document.querySelector('.form-item-block[data-item-id="61"]');
    expect(first.textContent).toContain('First matrix');
    expect(first.querySelector('#error-field-60')?.textContent).toMatch(/required/i);
    expect(second.querySelector('#error-field-61')?.textContent).toMatch(/required/i);
  });

  it('does not duplicate a real-time validation warning when submit redisplays the same error', async () => {
    const validator = await createValidator(`
      <div class="form-item-block" data-item-id="30"
           data-validation-condition='${BRANCHES_LT_UNITS}'
           data-validation-message="Branches must be less than local units">
        <label>Branches</label>
        <input id="field-30" name="field_value[30]" type="number" value="100">
        <div id="error-field-30" class="text-red-600 text-sm mt-1" style="display: none;"></div>
      </div>
      <div class="form-item-block" data-item-id="31">
        <label>Local units</label>
        <input id="field-31" name="field_value[31]" type="number" value="50">
      </div>`);
    const input = document.querySelector('#field-30');
    input.dispatchEvent(new Event('input', { bubbles: true }));
    expect(validator.validateForm()).toBe(false);
    validator.displayErrors();
    const block = document.querySelector('.form-item-block[data-item-id="30"]');
    const visible = Array.from(block.querySelectorAll('.text-red-600')).filter((node) => (
      node.style.display !== 'none' && node.textContent.trim()
    ));
    expect(visible).toHaveLength(1);
    expect(visible[0].textContent).toContain('Branches must be less than local units');
    expect(block.querySelector('#validation-warning-30')).toBeNull();
  });

  it('shows an item-level message when a highlighted field cannot take a cell error', async () => {
    const validator = await createValidator(`
      <div data-required="true" class="form-item-block" data-item-id="70">
        <label>People reached <span class="text-red-500">*</span></label>
      </div>`);
    validator.errors = [{
      field: null,
      container: document.querySelector('.form-item-block[data-item-id="70"]'),
      message: 'People reached is required',
      type: 'required',
    }];
    validator.displayErrors();
    const block = document.querySelector('.form-item-block[data-item-id="70"]');
    expect(block.classList.contains('bg-red-50')).toBe(true);
    expect(block.querySelector('#error-field-70')?.textContent).toContain('People reached is required');
  });

  it('still flags a required field inside a collapsed section', async () => {
    const validator = await createValidator(`
      <div id="section-container-590" data-section-type="standard" data-collapsible-id="590">
        <h4>Health and MHPSS
          <button type="button" class="collapse-toggle" aria-expanded="false">Collapse/Expand</button>
        </h4>
        <div data-collapsible-content style="display:none">
          ${requiredBlock({ itemId: '3023', value: '' })}
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('required');
  });

  it('keeps error-summary bullets on the same line as the message', async () => {
    const validator = await createValidator(requiredBlock({ value: '' }));
    expect(validator.validateForm()).toBe(false);
    validator.displayErrors();
    const list = document.querySelector('#validation-error-summary ul');
    const link = document.querySelector('#validation-error-summary .error-link');
    expect(list.classList.contains('validation-error-list')).toBe(true);
    expect(list.classList.contains('list-inside')).toBe(false);
    expect(link.tagName).toBe('BUTTON');
    expect(link.closest('li')).toBeTruthy();
  });

  it('expands a collapsed section when displaying validation errors', async () => {
    const validator = await createValidator(`
      <div id="section-container-590" data-section-type="standard" data-collapsible-id="590" data-aes-id="1">
        <h4>Health and MHPSS
          <button type="button" class="collapse-toggle" aria-expanded="false">Collapse/Expand</button>
        </h4>
        <div data-collapsible-content style="display:none">
          ${requiredBlock({ itemId: '3023', value: '' })}
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    validator.displayErrors();
    const content = document.querySelector('[data-collapsible-content]');
    const toggle = document.querySelector('.collapse-toggle');
    expect(content.style.display).not.toBe('none');
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
  });

  it('names the section and parent question in a sub-item required error', async () => {
    const validator = await createValidator(`
      <div id="section-container-590" data-section-type="standard">
        <h4>↳ Health and MHPSS
          <button type="button" class="collapse-toggle" aria-expanded="true">Collapse/Expand</button>
        </h4>
        <div data-collapsible-content>
          <div data-required="true" class="form-item-block" data-item-id="3023">
            <label>How many people completed a Mental Health training <span class="text-red-500">*</span></label>
            <input id="field-3023" name="field_value[3023]" required value="1">
          </div>
          <div data-required="true" class="form-item-block border-l-blue-200" data-item-id="3065">
            <label>↳ qweasd <span class="text-red-500">*</span></label>
            <input id="field-3065" name="field_value[3065]" required value="">
          </div>
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    expect(validator.errors[0].message).toContain('Health and MHPSS');
    expect(validator.errors[0].message).toContain('How many people completed a Mental Health training');
    expect(validator.errors[0].message).toContain('qweasd');
  });

  it('truncates long labels in the missing-fields summary and keeps the sub-item name', async () => {
    const longLabel = 'How many people completed a Mental Health and Psychosocial Support training delivered or supported by the National Society during this quarter?';
    const validator = await createValidator(`
      <div id="section-container-590" data-section-type="standard">
        <h4>Health and MHPSS</h4>
        <div data-required="true" class="form-item-block" data-item-id="3023">
          <label>${longLabel} <span class="text-red-500">*</span></label>
          <input id="field-3023" name="field_value[3023]" required value="1">
        </div>
        <div data-required="true" class="form-item-block border-l-blue-200" data-item-id="3065">
          <label>↳ qweasd <span class="text-red-500">*</span></label>
          <input id="field-3065" name="field_value[3065]" required value="">
        </div>
      </div>`);
    expect(validator.validateForm()).toBe(false);
    validator.displayErrors();
    const link = document.querySelector('#validation-error-summary .error-link');
    expect(link.textContent).toContain('Health and MHPSS:');
    expect(link.textContent).toContain('...');
    expect(link.textContent).toContain('qweasd');
    expect(link.textContent).not.toContain('during this quarter');
    expect(link.title).toContain(longLabel);
  });

  it('keeps the sum-rule result when truncating a long summary label', async () => {
    window.matrixHandler = {
      collectMatrixValidationErrors: vi.fn(() => ([
        {
          field: null,
          container: null,
          message: 'How many unique individuals were reached with award-funded WASH activities during this quarter? Count only people not reported in a previous month or quarter.\n*: the parts must add up to the total (parts 12, total 1).',
          type: 'sum_rule',
        },
      ])),
    };
    const validator = await createValidator('');
    expect(validator.validateForm()).toBe(false);
    validator.displayErrors();
    const link = document.querySelector('#validation-error-summary .error-link');
    expect(link.textContent).toContain('...');
    expect(link.textContent).toContain('the parts must add up to the total (parts 12, total 1).');
    expect(link.textContent).not.toContain('Count only people');
  });

  it('appends matrixHandler.collectMatrixValidationErrors to the error list', async () => {
    window.matrixHandler = {
      collectMatrixValidationErrors: vi.fn(() => ([
        {
          field: null,
          container: null,
          message: 'Bad matrix cell',
          type: 'matrix_cell',
        },
      ])),
    };
    const validator = await createValidator('');
    expect(validator.validateForm()).toBe(false);
    expect(errorTypes(validator)).toContain('matrix_cell');
    expect(window.matrixHandler.collectMatrixValidationErrors).toHaveBeenCalled();
  });
});
