/**
 * Funding Requirements headers used to store "Name (CODE)". The catalogue now
 * uses "CODE Name". The same appeal code must count as added.
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';

const scriptPath = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../plugins/upr/static/js/upr-emergency-coverage.js',
);

const CURRENT = 'MDRBD018 Bangladesh - Population Movement';
const OLD = 'Bangladesh - Population Movement (MDRBD018)';

let requestAnimationFrame;
const animationFrames = [];

function installCoverage() {
  window.requestAnimationFrame = (callback) => {
    animationFrames.push(callback);
    return animationFrames.length;
  };
  window.eval(readFileSync(scriptPath, 'utf8'));
}

function flushFrames() {
  while (animationFrames.length) {
    animationFrames.splice(0).forEach((callback) => callback());
  }
}

function fundingMatrix({ selected, stored = false }) {
  const storedAttrs = stored
    ? ' data-stored-header-value="true" data-filter-mismatch="true"'
    : '';
  document.body.innerHTML = `
    <div id="section-container-265">
      <h2>Funding Requirements for 2027</h2>
      <div class="matrix-container" data-field-id="967" data-matrix-config="{}">
        <select class="matrix-header-select" data-header-lookup-list-id="emergency_operations" data-header-state="ready">
          <option value="">Select...</option>
          <option value="${CURRENT}">${CURRENT}</option>
          <option value="${selected}"${storedAttrs} selected>${selected}</option>
        </select>
      </div>
    </div>`;
}

function refresh() {
  document.querySelector('select').dispatchEvent(new Event('change', { bubbles: true }));
  flushFrames();
}

function bannerText() {
  const banner = document.getElementById('upr-emergency-coverage-matrix-967');
  return banner ? banner.textContent : '';
}

beforeAll(() => {
  requestAnimationFrame = window.requestAnimationFrame;
  installCoverage();
  flushFrames();
});

afterAll(() => {
  window.requestAnimationFrame = requestAnimationFrame;
});

describe('emergency coverage and older saved labels', () => {
  it('does not list an appeal whose older label still has a current code', () => {
    fundingMatrix({ selected: OLD, stored: true });

    refresh();

    expect(bannerText()).toBe('');
  });

  it('still lists a saved appeal that is not in the current list, and the one that was not chosen', () => {
    fundingMatrix({ selected: 'Sudan Crisis (MDRS1001)', stored: true });

    refresh();

    const text = bannerText();
    expect(text).toContain('Not added');
    expect(text).toContain('Bangladesh - Population Movement');
    expect(text).toContain('MDRBD018');
    expect(text).toContain('Not applicable');
    expect(text).toContain('MDRS1001');
  });
});
