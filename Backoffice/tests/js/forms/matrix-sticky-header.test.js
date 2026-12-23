/**
 * When a matrix column header stays pinned while the page scrolls.
 */
import { describe, it, expect, afterEach } from 'vitest';

import {
  liveMatrixHeaderControl,
  matrixHeaderPinTop,
  pinMatrixColumnHeaders,
  shouldPinMatrixHeader,
  visibleMatrixHeaderPickerTrigger,
} from '../../../app/static/js/forms/modules/matrix/sticky-header.js';

const header = (top, bottom) => ({ top, bottom });
const table = (bottom) => ({ bottom });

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
