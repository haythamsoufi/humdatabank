/**
 * The `equals_sum_of` validation condition on the entry form.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import {
  evaluateSumCondition,
  isSumOutOfPageScope,
} from '../../../app/static/js/forms/modules/sum-condition.js';

const condition = { item_id: '1', condition_type: 'equals_sum_of', value_item_ids: [2, 3] };

const number = (id, value) => `<div class="form-item-block" data-item-id="${id}"><input value="${value}"></div>`;

function mount(html) {
  document.body.innerHTML = `<form>${html}</form>`;
}

describe('equals_sum_of', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  it('compares the total with the sum of its parts', () => {
    mount(number(1, 10) + number(2, 4) + number(3, 6));
    expect(evaluateSumCondition(condition)).toBe(true);
    mount(number(1, 10) + number(2, 4) + number(3, 5));
    expect(evaluateSumCondition(condition)).toBe(false);
  });

  it('reads matrix totals from a b64-encoded hidden payload', () => {
    const matrix = (id, value) => `
      <div class="form-item-block" data-item-id="${id}" data-item-type="matrix">
        <div class="matrix-container" data-matrix-config="{}">
          <input type="hidden" id="matrix-data-${id}" value="b64:${btoa(JSON.stringify({ Male_m1_actual: value }))}">
        </div>
      </div>`;
    mount(matrix(1, 10) + matrix(2, 4) + matrix(3, 6));
    expect(evaluateSumCondition(condition)).toBe(true);
  });

  it('ignores hidden parts and adds every repeat entry', () => {
    mount(
      number(1, 10)
      + `<div class="relevance-hidden">${number(2, 100)}</div>`
      + number(3, 4)
      + number(3, 6),
    );
    expect(evaluateSumCondition(condition)).toBe(true);
  });

  it('is left to the server when page submit cannot see every item', () => {
    const otherPage = (html) => `<div class="relevance-hidden" data-ifrc-page-validate-scope="1">${html}</div>`;
    mount(number(1, 10) + otherPage(number(2, 4)) + number(3, 6));
    expect(isSumOutOfPageScope({ conditions: [condition] })).toBe(true);
    expect(evaluateSumCondition(condition)).toBe(true);
  });
});
