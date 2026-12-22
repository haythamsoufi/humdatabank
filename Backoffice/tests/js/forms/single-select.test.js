/**
 * Unit tests for single-select.js (custom single-choice dropdown).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

vi.mock('../../../app/static/js/forms/modules/debug.js', () => ({
  debugLog: vi.fn(),
}));

import { initSingleSelect } from '../../../app/static/js/forms/modules/single-select.js';

function mountSingleSelect({
  fieldId = '42',
  selected = '',
  disabled = false,
  options = [
    { value: 'alpha', label: 'Alpha' },
    { value: 'bravo', label: 'Bravo' },
  ],
} = {}) {
  const optionHtml = options
    .map((opt) => `<option value="${opt.value}"${opt.value === selected ? ' selected' : ''}>${opt.label}</option>`)
    .join('');
  document.body.innerHTML = `
    <div class="relative mt-1 single-select" data-field-id="${fieldId}" data-field-item-id="${fieldId}">
      <button type="button" class="single-select-btn" data-field-id="${fieldId}" ${disabled ? 'disabled' : ''}>
        <span class="single-select-text">Select...</span>
      </button>
      <div class="single-select-dropdown multi-select-dropdown hidden" data-field-id="${fieldId}"></div>
      <select name="field_value[${fieldId}]" id="field-${fieldId}" class="single-select-native" data-field-item-id="${fieldId}" ${disabled ? 'disabled' : ''}>
        <option value="">Select...</option>
        ${optionHtml}
      </select>
    </div>`;
}

function wrap() {
  return document.querySelector('.single-select');
}

function button() {
  return document.querySelector('.single-select-btn');
}

function dropdown() {
  return document.querySelector('.single-select-dropdown');
}

function select() {
  return document.querySelector('select');
}

function buttonText() {
  return button().querySelector('.single-select-text').textContent;
}

describe('initSingleSelect', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    window.t = (k) => k;
  });

  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('hides the native select and shows the selected label on init', async () => {
    mountSingleSelect({ selected: 'bravo' });
    initSingleSelect();

    expect(wrap().classList.contains('single-select--enhanced')).toBe(true);
    expect(buttonText()).toBe('Bravo');
    expect(select().value).toBe('bravo');
    expect(select().name).toBe('field_value[42]');
  });

  it('opens the custom dropdown on button click and closes it on a second click', async () => {
    mountSingleSelect();
    initSingleSelect();

    expect(dropdown().classList.contains('hidden')).toBe(true);
    button().click();
    expect(dropdown().classList.contains('hidden')).toBe(false);
    expect(dropdown().style.position).toBe('fixed');
    expect(button().getAttribute('aria-expanded')).toBe('true');

    button().click();
    expect(dropdown().classList.contains('hidden')).toBe(true);
    expect(button().getAttribute('aria-expanded')).toBe('false');
  });

  it('writes the chosen option to the native select and updates the button label', async () => {
    mountSingleSelect();
    initSingleSelect();

    const changes = [];
    select().addEventListener('change', () => changes.push(select().value));

    button().click();
    dropdown().querySelector('.single-select-option[data-value="alpha"]').click();

    expect(select().value).toBe('alpha');
    expect(buttonText()).toBe('Alpha');
    expect(changes).toEqual(['alpha']);
    expect(dropdown().classList.contains('hidden')).toBe(true);
  });

  it('closes an open dropdown when clicking outside', async () => {
    mountSingleSelect();
    initSingleSelect();

    button().click();
    expect(dropdown().classList.contains('hidden')).toBe(false);

    document.body.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    expect(dropdown().classList.contains('hidden')).toBe(true);
  });

  it('does not open a disabled control', async () => {
    mountSingleSelect({ disabled: true });
    initSingleSelect();

    expect(button().disabled).toBe(true);
    button().click();
    expect(dropdown().classList.contains('hidden')).toBe(true);
  });

  it('syncs the button label when the native select value is set programmatically', async () => {
    mountSingleSelect();
    initSingleSelect();

    select().value = 'bravo';
    expect(buttonText()).toBe('Bravo');
  });

  it('rebuilds options when the native select list changes', async () => {
    mountSingleSelect();
    initSingleSelect();

    const opt = document.createElement('option');
    opt.value = 'charlie';
    opt.textContent = 'Charlie';
    select().appendChild(opt);

    button().click();
    expect(dropdown().querySelector('.single-select-option[data-value="charlie"]')).not.toBeNull();
  });

  it('omits hidden native options from the custom menu', async () => {
    mountSingleSelect();
    initSingleSelect();

    select().querySelector('option[value="alpha"]').hidden = true;
    button().click();
    expect(dropdown().querySelector('.single-select-option[data-value="alpha"]')).toBeNull();
    expect(dropdown().querySelector('.single-select-option[data-value="bravo"]')).not.toBeNull();
  });

  it('re-enhances cloned wrappers after repeatEntryAdded', async () => {
    mountSingleSelect({ selected: 'alpha' });
    initSingleSelect();

    const clone = wrap().cloneNode(true);
    clone.querySelector('select').id = 'field-42-clone';
    clone.querySelector('select').value = 'bravo';
    document.body.appendChild(clone);
    document.dispatchEvent(new CustomEvent('repeatEntryAdded'));

    const cloneBtn = clone.querySelector('.single-select-btn');
    expect(cloneBtn.querySelector('.single-select-text').textContent).toBe('Bravo');
    cloneBtn.click();
    expect(clone.querySelector('.single-select-dropdown').classList.contains('hidden')).toBe(false);
  });
});
