/**
 * Resource edit encodes title/description fields on the outbound FormData
 * copy so the visible inputs stay readable.
 */
import { describe, it, expect, afterEach } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

function loadEncoder() {
  const source = fs.readFileSync(
    path.resolve(__dirname, '../../../app/static/js/admin/resource-form-waf.js'),
    'utf8'
  );
  // The module is an IIFE that assigns window.encodeResourceFormData.
  // eslint-disable-next-line no-new-func
  new Function(source)();
  return window.encodeResourceFormData;
}

describe('resource-form-waf', () => {
  afterEach(() => {
    document.body.replaceChildren();
    delete window.encodeResourceFormData;
  });

  it('encodes title and description on FormData without changing the inputs', () => {
    const parsed = new DOMParser().parseFromString(
      `<form enctype="multipart/form-data">
        <input type="text" name="default_title" value="Appeal; 50% funded">
        <textarea name="default_description">Notes &amp; follow-up</textarea>
        <input type="text" name="external_url_en" value="https://youtu.be/p7JOBPItKzY">
        <input type="hidden" name="csrf_token" value="tok">
      </form>`,
      'text/html'
    );
    document.body.appendChild(parsed.querySelector('form'));
    const form = document.querySelector('form');
    const title = form.querySelector('[name="default_title"]');
    const description = form.querySelector('[name="default_description"]');
    const encode = loadEncoder();
    const formData = new FormData(form);

    encode(form, formData);

    expect(title.value).toBe('Appeal; 50% funded');
    expect(description.value).toBe('Notes & follow-up');
    expect(formData.get('default_title')).not.toBe(title.value);
    expect(formData.get('external_url_en')).toBe('https://youtu.be/p7JOBPItKzY');
    expect(decodeURIComponent(escape(atob(formData.get('default_title'))))).toBe(title.value);
    expect(decodeURIComponent(escape(atob(formData.get('default_description'))))).toBe(description.value);
  });
});
