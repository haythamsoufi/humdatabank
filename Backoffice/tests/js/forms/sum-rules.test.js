/**
 * Client check for generic sum rules.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { collectSumRuleErrors } from '../../../app/static/js/forms/modules/sum-rules.js';

function mount(html) {
  document.body.innerHTML = `<form>${html}</form>`;
}

describe('collectSumRuleErrors', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  it('accepts parts that add up to the total', () => {
    mount(`
      <div class="form-item-block" data-item-id="1" data-sum-rule='{"source_item_ids":[2,3]}'>
        <label>Overall</label>
        <input value="10">
      </div>
      <div class="form-item-block" data-item-id="2"><input value="4"></div>
      <div class="form-item-block" data-item-id="3"><input value="6"></div>
    `);
    expect(collectSumRuleErrors()).toEqual([]);
  });

  it('names the target when the parts do not add up', () => {
    mount(`
      <div class="form-item-block" data-item-id="1" data-sum-rule='{"source_item_ids":[2,3]}'>
        <label>Overall</label>
        <input value="10">
      </div>
      <div class="form-item-block" data-item-id="2"><input value="4"></div>
      <div class="form-item-block" data-item-id="3"><input value="5"></div>
    `);
    const errors = collectSumRuleErrors();
    expect(errors).toHaveLength(1);
    expect(errors[0].message).toContain('Overall');
    expect(errors[0].field).toBeInstanceOf(HTMLElement);
    expect(errors[0].container?.getAttribute('data-item-id')).toBe('1');
  });

  it('reads matrix totals from a b64-encoded hidden payload', () => {
    const total = 'b64:' + btoa(JSON.stringify({ Male_m1_actual: 10 }));
    const partA = 'b64:' + btoa(JSON.stringify({ Male_m1_actual: 4 }));
    const partB = 'b64:' + btoa(JSON.stringify({ Male_m1_actual: 6 }));
    mount(`
      <div class="form-item-block" data-item-id="1" data-item-type="matrix" data-sum-rule='{"source_item_ids":[2,3]}'>
        <label>Overall</label>
        <div class="matrix-container" data-matrix-config="{}">
          <input type="hidden" id="matrix-data-1" name="field_value[1]" value="${total}">
        </div>
      </div>
      <div class="form-item-block" data-item-id="2" data-item-type="matrix">
        <div class="matrix-container" data-matrix-config="{}">
          <input type="hidden" id="matrix-data-2" name="field_value[2]" value="${partA}">
        </div>
      </div>
      <div class="form-item-block" data-item-id="3" data-item-type="matrix">
        <div class="matrix-container" data-matrix-config="{}">
          <input type="hidden" id="matrix-data-3" name="field_value[3]" value="${partB}">
        </div>
      </div>
    `);
    expect(collectSumRuleErrors()).toEqual([]);
  });

  it('skips the check when the yes/no gate is no', () => {
    mount(`
      <div class="form-item-block" data-item-id="9">
        <input type="radio" name="gate" value="no" checked>
      </div>
      <div class="form-item-block" data-item-id="1" data-sum-rule='{"source_item_ids":[2],"gate_item_id":9}'>
        <label>Overall</label>
        <input value="10">
      </div>
      <div class="form-item-block" data-item-id="2"><input value="1"></div>
    `);
    expect(collectSumRuleErrors()).toEqual([]);
  });
});
