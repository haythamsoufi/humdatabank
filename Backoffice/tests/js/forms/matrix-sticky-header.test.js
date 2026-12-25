/**
 * When a matrix column header stays pinned while the page scrolls.
 */
import { describe, it, expect, afterEach } from 'vitest';

import { __configFlag } from '../../../app/static/js/forms/modules/matrix/formatting.js';
import {
  liveMatrixHeaderControl,
  matrixHeaderPinTop,
  pageHeaderVisualBottom,
  pinMatrixColumnHeaders,
  shouldPinMatrixHeader,
  visibleMatrixHeaderPickerTrigger,
} from '../../../app/static/js/forms/modules/matrix/sticky-header.js';

const header = (top, bottom) => ({ top, bottom });
const table = (bottom) => ({ bottom });

describe('sticky column headers config', () => {
  it('stays off unless the matrix opts in', () => {
    expect(__configFlag(undefined, false)).toBe(false);
    expect(__configFlag(false, false)).toBe(false);
    expect(__configFlag(true, false)).toBe(true);
  });
});

describe('shouldPinMatrixHeader', () => {
  it('pins once the header has scrolled above the nav and the table is still on screen', () => {
    expect(shouldPinMatrixHeader(header(-80, -10), table(900), 56)).toBe(true);
  });

  it('does not pin while the header is still visible', () => {
    expect(shouldPinMatrixHeader(header(80, 160), table(900), 56)).toBe(false);
    expect(shouldPinMatrixHeader(header(20, 90), table(900), 56)).toBe(false);
  });

  it('pins as soon as the first row starts going under the pinned page header', () => {
    expect(shouldPinMatrixHeader(header(119, 190), table(900), 118, true)).toBe(false);
    expect(shouldPinMatrixHeader(header(118, 189), table(900), 118, true)).toBe(true);
    expect(shouldPinMatrixHeader(header(117, 188), table(900), 118, true)).toBe(true);
  });

  it('lets go once the table has scrolled past the pinned header', () => {
    expect(shouldPinMatrixHeader(header(-400, -330), table(80), 56)).toBe(false);
  });

  it('ignores a header with no height', () => {
    expect(shouldPinMatrixHeader(header(0, 0), table(900), 56)).toBe(false);
  });
});

describe('pageHeaderVisualBottom', () => {
  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('uses the clipped edge while the page header is pinning shut', () => {
    document.body.innerHTML = '<header class="fb-toolbar-header"></header>';
    const header = document.querySelector('header');
    header.getBoundingClientRect = () => ({ top: 56, bottom: 170, height: 114 });
    header.getClientRects = () => [{ top: 56, bottom: 170, height: 114 }];
    header.style.clipPath = 'inset(0px 0px 44px 0px)';
    expect(pageHeaderVisualBottom(header)).toBe(126);
  });
});

describe('matrixHeaderPinTop', () => {
  it('pins below the app nav when that is the lowest chrome', () => {
    expect(matrixHeaderPinTop({ navBottom: 56 })).toBe(56);
  });

  it('pins directly below the page header', () => {
    expect(matrixHeaderPinTop({
      navBottom: 56,
      pageHeaderBottom: 118,
    })).toBe(118);
  });

  it('clears a sticky section stepper when that preview is on', () => {
    expect(matrixHeaderPinTop({
      navBottom: 56,
      pageHeaderBottom: 118,
      stepperBottom: 210,
    })).toBe(210);
  });
});

describe('pinMatrixColumnHeaders clone sync', () => {
  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('updates a pinned selectable header after Loading... is replaced', async () => {
    document.body.innerHTML = `
      <div class="matrix-container">
        <div class="matrix-table-scroll">
          <table>
            <thead>
              <tr>
                <th>
                  <div class="matrix-header-picker">
                    <button type="button" class="matrix-header-picker-trigger">
                      <span class="matrix-header-picker-label matrix-header-picker-label--placeholder">Loading...</span>
                    </button>
                  </div>
                </th>
              </tr>
            </thead>
            <tbody><tr><td>0</td></tr></tbody>
          </table>
        </div>
      </div>`;

    const container = document.querySelector('.matrix-container');
    pinMatrixColumnHeaders(container);

    const liveLabel = container.querySelector('.matrix-header-picker-label');
    liveLabel.textContent = 'Select...';

    await vi.waitFor(() => {
      const pinnedLabel = document.querySelector('.matrix-pinned-header .matrix-header-picker-label');
      expect(pinnedLabel).not.toBeNull();
      expect(pinnedLabel.textContent).toBe('Select...');
    });
  });

  it('updates a pinned selectable header after a column value is chosen', async () => {
    document.body.innerHTML = `
      <div class="matrix-container">
        <div class="matrix-table-scroll">
          <table>
            <thead>
              <tr>
                <th>
                  <div class="matrix-header-picker">
                    <button type="button" class="matrix-header-picker-trigger">
                      <span class="matrix-header-picker-label matrix-header-picker-label--placeholder">Select...</span>
                    </button>
                  </div>
                </th>
              </tr>
            </thead>
            <tbody><tr><td>0</td></tr></tbody>
          </table>
        </div>
      </div>`;

    const container = document.querySelector('.matrix-container');
    pinMatrixColumnHeaders(container);

    const liveLabel = container.querySelector('.matrix-header-picker-label');
    liveLabel.textContent = 'MDRMM023 Myanmar';
    liveLabel.classList.remove('matrix-header-picker-label--placeholder');

    await vi.waitFor(() => {
      const pinnedLabel = document.querySelector('.matrix-pinned-header .matrix-header-picker-label');
      expect(pinnedLabel.textContent).toBe('MDRMM023 Myanmar');
      expect(pinnedLabel.classList.contains('matrix-header-picker-label--placeholder')).toBe(false);
    });
  });

  it('maps a pinned picker trigger back to the live header trigger', () => {
    document.body.innerHTML = `
      <div class="matrix-container">
        <div class="matrix-table-scroll">
          <table>
            <thead>
              <tr>
                <th>
                  <div class="matrix-header-picker">
                    <button type="button" class="matrix-header-picker-trigger" id="live-trigger">
                      <span class="matrix-header-picker-label">Select...</span>
                    </button>
                    <select class="matrix-header-select" data-col-name="EA1" data-field-id="967">
                      <option value="">Select...</option>
                    </select>
                  </div>
                </th>
              </tr>
            </thead>
            <tbody><tr><td>0</td></tr></tbody>
          </table>
        </div>
      </div>`;

    const container = document.querySelector('.matrix-container');
    pinMatrixColumnHeaders(container);

    const liveTrigger = container.querySelector('.matrix-header-picker-trigger');
    const pinnedTrigger = document.querySelector('.matrix-pinned-header .matrix-header-picker-trigger');
    expect(pinnedTrigger).not.toBeNull();
    expect(pinnedTrigger).not.toBe(liveTrigger);
    expect(liveMatrixHeaderControl(pinnedTrigger)).toBe(liveTrigger);
    expect(liveMatrixHeaderControl(liveTrigger)).toBe(liveTrigger);
  });

  it('keeps pinned header cells the same width as the live columns after a refresh', async () => {
    document.body.innerHTML = `
      <div class="matrix-container">
        <div class="matrix-table-scroll">
          <table>
            <thead>
              <tr>
                <th>
                  <div class="matrix-header-picker">
                    <button type="button" class="matrix-header-picker-trigger">
                      <span class="matrix-header-picker-label">Select...</span>
                    </button>
                    <select class="matrix-header-select" data-col-name="EA1" data-field-id="967">
                      <option value="">Select...</option>
                    </select>
                  </div>
                </th>
                <th>Total</th>
              </tr>
            </thead>
            <tbody><tr><td>0</td><td>0</td></tr></tbody>
          </table>
        </div>
      </div>`;

    const rect = (width, height = 40) => ({
      x: 0, y: 0, top: 0, left: 0, right: width, bottom: height, width, height,
      toJSON() { return this; },
    });
    const container = document.querySelector('.matrix-container');
    const table = container.querySelector('table');
    const scrollEl = container.querySelector('.matrix-table-scroll');
    const cells = Array.from(container.querySelectorAll('thead th'));
    table.getBoundingClientRect = () => rect(300, 200);
    scrollEl.getBoundingClientRect = () => rect(300, 200);
    Object.defineProperty(scrollEl, 'clientWidth', { value: 300 });
    Object.defineProperty(scrollEl, 'clientHeight', { value: 200 });
    container.querySelector('thead').getBoundingClientRect = () => ({
      ...rect(300, 40),
      top: -20,
      bottom: 20,
    });
    cells[0].getBoundingClientRect = () => rect(180);
    cells[1].getBoundingClientRect = () => rect(120);

    pinMatrixColumnHeaders(container);
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));

    const liveLabel = container.querySelector('.matrix-header-picker-label');
    liveLabel.textContent = 'MDRMM023 Myanmar';

    await vi.waitFor(() => {
      const pinnedCells = document.querySelectorAll('.matrix-pinned-header thead th');
      expect(pinnedCells[0].style.width).toBe('180px');
      expect(pinnedCells[1].style.width).toBe('120px');
      expect(pinnedCells[0].querySelector('.matrix-header-picker-label').textContent).toBe('MDRMM023 Myanmar');
    });
  });

  it('uses the pinned trigger as the visible anchor while that header is pinned', () => {
    document.body.innerHTML = `
      <div class="matrix-container">
        <div class="matrix-table-scroll">
          <table>
            <thead>
              <tr>
                <th>
                  <div class="matrix-header-picker">
                    <button type="button" class="matrix-header-picker-trigger">
                      <span class="matrix-header-picker-label">Select...</span>
                    </button>
                    <select class="matrix-header-select" data-col-name="EA1" data-field-id="967">
                      <option value="">Select...</option>
                    </select>
                  </div>
                </th>
              </tr>
            </thead>
            <tbody><tr><td>0</td></tr></tbody>
          </table>
        </div>
      </div>`;

    const container = document.querySelector('.matrix-container');
    pinMatrixColumnHeaders(container);

    const livePicker = container.querySelector('.matrix-header-picker');
    const liveTrigger = livePicker.querySelector('.matrix-header-picker-trigger');
    expect(visibleMatrixHeaderPickerTrigger(livePicker)).toBe(liveTrigger);

    document.querySelector('.matrix-pinned-header').classList.add('is-active');
    const pinnedTrigger = document.querySelector('.matrix-pinned-header .matrix-header-picker-trigger');
    expect(visibleMatrixHeaderPickerTrigger(livePicker)).toBe(pinnedTrigger);
  });
});
