/**
 * What collectHiddenFieldsForSubmission tells the server relevance has hidden.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

vi.mock('../../../app/static/js/forms/modules/debug.js', () => ({
  debugLog: vi.fn(),
  debugWarn: vi.fn(),
}));

function block(id, extraClass = '', type = 'indicator') {
  return `<div class="form-item-block ${extraClass}" data-item-id="${id}" data-item-type="${type}"></div>`;
}

function section(id, { extraClass = '', attrs = '', body = '' } = {}) {
  // Sections carry data-item-id too, and their ids overlap item ids.
  return `<div id="section-container-${id}" class="${extraClass}" data-item-id="${id}"
               data-relevance-condition='{}' ${attrs}>${body}</div>`;
}

async function collect(html) {
  document.body.innerHTML = `<form id="focalDataEntryForm">${html}</form>`;
  vi.resetModules();
  await import('../../../app/static/js/forms/modules/conditions.js');
  window.collectHiddenFieldsForSubmission();
  const ids = (name) => document.getElementById(name).value.split(',').filter(Boolean).sort();
  return { fields: ids('hidden_fields_to_clear'), sections: ids('hidden_sections_to_skip') };
}

describe('collectHiddenFieldsForSubmission', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  afterEach(() => {
    delete window.__ifrcPagination;
    delete window.collectHiddenFieldsForSubmission;
    document.body.innerHTML = '';
  });

  it('keeps hidden section ids out of the item id list', async () => {
    const result = await collect(
      section(7, {
        extraClass: 'relevance-hidden',
        body: block(100) + block(101, '', 'blank') + section(8, { body: block(102) }),
      }) + block(200, 'relevance-hidden') + block(201)
    );
    expect(result.fields).toEqual(['100', '102', '200']);
    expect(result.sections).toEqual(['7', '8']);
  });

  it('includes the items of a relevance-hidden section on another page', async () => {
    window.__ifrcPagination = { getCurrentPageNumber: () => 1 };
    const result = await collect(
      section(7, { extraClass: 'relevance-hidden', attrs: 'data-page-number="2"', body: block(100) })
    );
    expect(result).toEqual({ fields: ['100'], sections: ['7'] });
  });

  it('does not treat a section hidden only by pagination or navigation as hidden', async () => {
    const result = await collect(
      section(7, { extraClass: 'hidden', attrs: 'style="display: none"', body: block(100) })
    );
    expect(result).toEqual({ fields: [], sections: [] });
  });

  it('ignores the markers page validation borrows to narrow its scope', async () => {
    const result = await collect(
      section(7, {
        extraClass: 'relevance-hidden',
        attrs: 'data-ifrc-page-validate-scope="1"',
        body: block(100),
      })
    );
    expect(result).toEqual({ fields: [], sections: [] });
  });

  it('empties both lists once everything is visible again', async () => {
    await collect(section(7, { extraClass: 'relevance-hidden', body: block(100) }));
    document.getElementById('section-container-7').classList.remove('relevance-hidden');
    window.collectHiddenFieldsForSubmission();
    expect(document.getElementById('hidden_fields_to_clear').value).toBe('');
    expect(document.getElementById('hidden_sections_to_skip').value).toBe('');
  });
});
