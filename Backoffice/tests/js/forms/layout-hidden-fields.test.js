/**
 * Hidden questions must not reserve a column, so the next visible question
 * can sit beside the one before the gap.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

vi.mock('../../../app/static/js/forms/modules/debug.js', () => ({
  debugLog: vi.fn(),
  debugWarn: vi.fn(),
}));

function field(id, label, { width = 6, hidden = false, breakAfter = false } = {}) {
  return `
    <div class="form-item-block${hidden ? ' relevance-hidden' : ''}" data-item-id="${id}"
         data-layout-width="${width}" data-layout-break="${breakAfter ? 'true' : 'false'}">
      <label>${label}</label>
      <input id="field-${id}" name="field_value[${id}]" value="${label}">
    </div>`;
}

function mountSection() {
  document.body.innerHTML = `
    <div id="section-container-10" data-section-type="standard">
      <div data-collapsible-content>
        ${field(1, 'Started')}
        ${field(2, 'Request date', { hidden: true })}
        ${field(3, 'Start date', { hidden: true })}
        ${field(4, 'Sectors')}
        ${field(5, 'People', { width: 12 })}
      </div>
    </div>`;
  return document.getElementById('section-container-10');
}

function rowLabels(section) {
  return [...section.querySelectorAll('[data-layout-row]')].map(row =>
    [...row.querySelectorAll('.form-item-block')]
      .filter(block => !block.classList.contains('relevance-hidden'))
      .map(block => block.querySelector('label').textContent)
  );
}

describe('layout packing with hidden questions', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    window.innerWidth = 1200;
  });

  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('places the next visible half-width question beside the previous one', async () => {
    const section = mountSection();
    const { applyLayoutToSection } = await import('../../../app/static/js/forms/modules/layout.js');

    applyLayoutToSection(section);

    expect(rowLabels(section)).toEqual([
      ['Started', 'Sectors'],
      ['People'],
    ]);
    expect(document.getElementById('field-2').value).toBe('Request date');
  });

  it('regroups the row when a hidden question becomes visible', async () => {
    const section = mountSection();
    const layout = await import('../../../app/static/js/forms/modules/layout.js');
    layout.initLayout();
    layout.applyLayoutToSection(section);

    section.querySelectorAll('.relevance-hidden').forEach(block => {
      block.classList.remove('relevance-hidden');
      const wrapper = block.parentElement;
      if (wrapper) {
        wrapper.classList.remove('hidden');
        wrapper.style.display = '';
      }
    });
    document.dispatchEvent(new CustomEvent('ifrc:relevance-settled'));

    expect(rowLabels(section)).toEqual([
      ['Started', 'Request date'],
      ['Start date', 'Sectors'],
      ['People'],
    ]);
    expect(document.getElementById('field-1').value).toBe('Started');
  });

  it('keeps focus in the field while newly shown questions regroup the row', async () => {
    const section = mountSection();
    const layout = await import('../../../app/static/js/forms/modules/layout.js');
    layout.initLayout();
    layout.applyLayoutToSection(section);

    const input = document.getElementById('field-1');
    input.focus();
    input.setSelectionRange(3, 3);
    section.querySelectorAll('.relevance-hidden').forEach(block => {
      block.classList.remove('relevance-hidden');
      const wrapper = block.parentElement;
      if (wrapper) {
        wrapper.classList.remove('hidden');
        wrapper.style.display = '';
      }
    });
    document.dispatchEvent(new CustomEvent('ifrc:relevance-settled'));

    expect(document.activeElement).toBe(input);
    expect(input.isConnected).toBe(true);
    expect(input.selectionStart).toBe(3);
    expect(rowLabels(section)).toEqual([
      ['Started', 'Request date'],
      ['Start date', 'Sectors'],
      ['People'],
    ]);
  });

  it('leaves the focused input alone when a later check does not change visibility', async () => {
    const section = mountSection();
    const layout = await import('../../../app/static/js/forms/modules/layout.js');
    layout.initLayout();
    layout.applyLayoutToSection(section);

    const input = document.getElementById('field-1');
    input.focus();
    input.setSelectionRange(2, 2);
    const before = input;
    document.dispatchEvent(new CustomEvent('ifrc:relevance-settled'));

    expect(document.getElementById('field-1')).toBe(before);
    expect(document.activeElement).toBe(before);
    expect(before.selectionStart).toBe(2);
    expect(rowLabels(section)).toEqual([
      ['Started', 'Sectors'],
      ['People'],
    ]);
  });

  it('still starts a new row when Force new row is set on a visible question', async () => {
    document.body.innerHTML = `
      <div id="section-container-11" data-section-type="standard">
        <div data-collapsible-content>
          ${field(1, 'Started', { breakAfter: true })}
          ${field(2, 'Sectors')}
        </div>
      </div>`;
    const { applyLayoutToSection } = await import('../../../app/static/js/forms/modules/layout.js');

    applyLayoutToSection(document.getElementById('section-container-11'));

    expect(rowLabels(document.getElementById('section-container-11'))).toEqual([
      ['Started'],
      ['Sectors'],
    ]);
  });
});
