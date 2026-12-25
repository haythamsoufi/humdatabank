/**
 * Unit tests for waf-form-payload.js — WAF wrap/chunk on the outbound
 * FormData copy, leaving visible entry-form fields unchanged.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  protectFormDataForWaf,
  installNativeSubmitWafPayload,
} from '../../../app/static/js/forms/modules/waf-form-payload.js';
import { decodeB64 } from '../../../app/static/js/forms/modules/question-text-waf-encode.js';

function buildForm(html) {
  const parsed = new DOMParser().parseFromString(
    `<form id="focalDataEntryForm" action="/assignment/4112">${html}</form>`,
    'text/html'
  );
  const form = parsed.getElementById('focalDataEntryForm');
  document.body.appendChild(form);
  return document.getElementById('focalDataEntryForm');
}

describe('waf-form-payload', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ url: '/assignment/4112' }));
    window.t = (k) => k;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    delete window.t;
    document.body.replaceChildren();
  });

  it('wraps matrix JSON on the outbound payload and leaves the hidden input raw', () => {
    const matrixJson = JSON.stringify({ '1_Amount': 7, note: 'Region A; total' });
    const form = buildForm(`
      <div class="form-item-block" data-item-type="matrix">
        <input type="hidden" name="field_value[1433]" value='${matrixJson}'>
      </div>
    `);
    const hidden = form.querySelector('input[name="field_value[1433]"]');
    const formData = new FormData(form);

    protectFormDataForWaf(form, formData);

    expect(hidden.value).toBe(matrixJson);
    expect(decodeB64(formData.get('field_value[1433]'))).toBe(matrixJson);
  });

  it('wraps and chunks a long textarea in FormData only', () => {
    const originalText = 'The five categories do not allow to show the entire PNS staff presence. '.repeat(8);
    const form = buildForm(`
      <div class="form-item-block" data-item-type="question" data-question-type="textarea">
        <textarea name="field_value[1489]"></textarea>
      </div>
    `);
    const textarea = form.querySelector('textarea[name="field_value[1489]"]');
    textarea.value = originalText;
    const formData = new FormData(form);

    protectFormDataForWaf(form, formData);

    expect(textarea.value).toBe(originalText);
    expect(form.querySelectorAll('input[name="field_value[1489]__c1"]')).toHaveLength(0);
    expect(String(formData.get('field_value[1489]')).startsWith('b64:')).toBe(true);
    expect(formData.get('field_value[1489]__c1')).toBeTruthy();
    const reassembled = [formData.get('field_value[1489]')]
      .concat(
        Array.from(formData.keys())
          .filter((key) => key.startsWith('field_value[1489]__c'))
          .sort()
          .map((key) => formData.get(key))
      )
      .join('');
    expect(decodeB64(reassembled)).toBe(originalText);
  });

  it('posts a protected payload on entry-form submit and leaves Comments readable', async () => {
    const originalText = 'The five categories do not allow to show the entire PNS staff presence. '.repeat(8);
    const form = buildForm(`
      <div class="form-item-block" data-item-type="question" data-question-type="textarea">
        <textarea name="field_value[1489]"></textarea>
      </div>
      <button type="submit" name="action" value="submit">Submit</button>
    `);
    const textarea = form.querySelector('textarea[name="field_value[1489]"]');
    textarea.value = originalText;

    installNativeSubmitWafPayload();
    installNativeSubmitWafPayload();

    const submitEvent = new Event('submit', { bubbles: true, cancelable: true });
    form.dispatchEvent(submitEvent);

    expect(submitEvent.defaultPrevented).toBe(true);
    expect(textarea.value).toBe(originalText);

    await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
    const posted = fetch.mock.calls[0][1].body;
    expect(String(posted.get('field_value[1489]')).startsWith('b64:')).toBe(true);
    expect(posted.get('field_value[1489]__c1')).toBeTruthy();
    expect(textarea.value).toBe(originalText);
  });

  it('does not intercept a submit that validation already cancelled', () => {
    const form = buildForm(`
      <div class="form-item-block" data-item-type="question" data-question-type="textarea">
        <textarea name="field_value[1]">Narrative; with punctuation.</textarea>
      </div>
    `);
    const textarea = form.querySelector('textarea');
    const originalValue = textarea.value;

    installNativeSubmitWafPayload();
    const submitEvent = new Event('submit', { bubbles: true, cancelable: true });
    submitEvent.preventDefault();
    form.dispatchEvent(submitEvent);

    expect(fetch).not.toHaveBeenCalled();
    expect(textarea.value).toBe(originalValue);
  });
});
