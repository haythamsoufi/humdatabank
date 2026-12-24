/**
 * Live same-form template variables in entry-form labels.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import {
  applyLiveLabels,
  resolveTemplate,
} from '../../../app/static/js/forms/modules/live-label-variables.js';

const payload = {
  variables: {
    activation_1_name: { source_item_id: 1852, default_value: 'Activation 1' },
  },
  resolved: { assignment_year: '2026' },
  labels: [{ item_id: 1900, template: '[activation_1_name]' }],
};

function mount({ name = '', hidden = false, title = 'Activation 1' } = {}) {
  document.body.innerHTML = `
    <div id="entry-form-ui">
      <div class="form-item-block${hidden ? ' relevance-hidden' : ''}" data-item-id="1852">
        <input id="field-1852" name="field_value[1852]" value="${name}">
      </div>
      <div class="form-item-block" data-item-id="1900">
        <label>1.1. <span class="js-live-entry-label" data-live-label-template="[activation_1_name]">${title}</span></label>
      </div>
    </div>
  `;
}

describe('live label variables', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  it('shows the typed name', () => {
    mount({ name: 'Flood response' });
    applyLiveLabels(payload);
    expect(document.querySelector('.js-live-entry-label').textContent).toBe('Flood response');
  });

  it('keeps the typed name when submit wraps the source as b64', () => {
    mount({ name: 'b64:' + btoa('qweasd') });
    applyLiveLabels(payload);
    expect(document.querySelector('.js-live-entry-label').textContent).toBe('qweasd');
  });

  it('falls back to the default when the name is empty', () => {
    mount({ name: '   ', title: 'Flood response' });
    applyLiveLabels(payload);
    expect(document.querySelector('.js-live-entry-label').textContent).toBe('Activation 1');
  });

  it('falls back when the name field is hidden', () => {
    mount({ name: 'Flood response', hidden: true, title: 'Flood response' });
    applyLiveLabels(payload);
    expect(document.querySelector('.js-live-entry-label').textContent).toBe('Activation 1');
  });

  it('keeps a saved non-live variable and writes the answer as text', () => {
    expect(resolveTemplate('[assignment_year] [activation_1_name]', {
      ...payload,
      variables: payload.variables,
    })).toBe('2026 Activation 1');

    mount({ name: '<b>Flood</b>' });
    applyLiveLabels(payload);
    const node = document.querySelector('.js-live-entry-label');
    expect(node.textContent).toBe('<b>Flood</b>');
    expect(node.innerHTML).toBe('&lt;b&gt;Flood&lt;/b&gt;');
  });
});
