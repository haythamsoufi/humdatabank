/**
 * List-library matrix search: when allow_other is on and the typed name is
 * not in the list, the dropdown proposes adding that name.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../app/static/js/forms/modules/debug.js', () => ({
    debugLog: vi.fn(),
    debugError: vi.fn(),
    debugWarn: vi.fn(),
}));

import { matrixSearchUiMixin } from '../../../app/static/js/forms/modules/matrix/search-ui.js';

const FIELD_ID = '1701';

function buildHandler({ allowOther = true, typed = '', existing = [] } = {}) {
    document.body.innerHTML = `
      <div class="matrix-container" data-field-id="${FIELD_ID}" data-can-edit="true">
        <input id="matrix-row-search-${FIELD_ID}" data-field-id="${FIELD_ID}"
               data-allow-other="${allowOther ? 'true' : 'false'}" value="${typed}">
        <div id="matrix-search-results-${FIELD_ID}"></div>
      </div>
    `;
    const handler = Object.create(matrixSearchUiMixin);
    handler.matrices = new Map([[FIELD_ID, {
        container: document.querySelector('.matrix-container'),
        config: { allow_other: allowOther },
    }]]);
    handler.collapsedDropdownGroups = new Map();
    handler.getExistingRows = () => existing;
    handler.addDynamicRow = vi.fn(() => true);
    handler.sortMatrixRows = vi.fn();
    handler.applyManualRowHighlighting = vi.fn();
    handler.updateLegendVisibility = vi.fn();
    handler._canEditMatrix = () => true;
    return handler;
}

describe('matrix search Other option', () => {
    beforeEach(() => {
        window.t = (key) => key;
        window.tf = (key, vars) => key.replace('%(name)s', vars.name);
    });

    it('proposes adding a typed name when the list has no match', () => {
        const handler = buildHandler({ typed: 'Solar lamps' });
        handler.renderSearchResults(FIELD_ID, []);
        const dropdown = document.getElementById(`matrix-search-results-${FIELD_ID}`);
        expect(dropdown.textContent).toContain('Add "Solar lamps"');
        expect(dropdown.textContent).not.toContain('No options found');
        const other = dropdown.querySelector('.matrix-other-option');
        expect(other.dataset.customLabel).toBe('Solar lamps');
    });

    it('adds the proposed name when that option is chosen', () => {
        const handler = buildHandler({ typed: 'Solar lamps' });
        handler.renderSearchResults(FIELD_ID, []);
        handler.handleOtherRowOption(document.querySelector('.matrix-other-option'));
        expect(handler.addDynamicRow).toHaveBeenCalledWith(
            FIELD_ID, 'Solar lamps', { _id: 'Solar lamps', id: 'Solar lamps' }, 'Solar lamps', false
        );
    });

    it('does not propose adding a name that is already a row', () => {
        const handler = buildHandler({ typed: 'Solar lamps', existing: ['Solar lamps'] });
        handler.renderSearchResults(FIELD_ID, []);
        const dropdown = document.getElementById(`matrix-search-results-${FIELD_ID}`);
        expect(dropdown.querySelector('.matrix-other-option')).toBeNull();
        expect(dropdown.textContent).toContain('No options found');
    });

    it('still says no options found when Other is not allowed', () => {
        const handler = buildHandler({ allowOther: false, typed: 'Solar lamps' });
        handler.renderSearchResults(FIELD_ID, []);
        const dropdown = document.getElementById(`matrix-search-results-${FIELD_ID}`);
        expect(dropdown.textContent).toContain('No options found');
        expect(dropdown.querySelector('.matrix-other-option')).toBeNull();
    });

    it('keeps Other at the bottom when some list options match', () => {
        const handler = buildHandler({ typed: 'Blank' });
        handler.renderSearchResults(FIELD_ID, [{ value: 'Blankets', data: { id: '1' } }]);
        const dropdown = document.getElementById(`matrix-search-results-${FIELD_ID}`);
        expect(dropdown.textContent).toContain('Blankets');
        expect(dropdown.textContent).toContain('Other (please specify)...');
        expect(dropdown.querySelector('.matrix-other-option').dataset.customLabel).toBeUndefined();
    });
});

describe('matrix search dropdown stays open for Other clicks', () => {
    it('does not hide the results panel on mousedown over the Add option', async () => {
        const { matrixHandler } = await import('../../../app/static/js/forms/modules/matrix-handler.js');
        document.body.innerHTML = `
          <div class="matrix-container" data-field-id="${FIELD_ID}" data-can-edit="true">
            <table><tbody>
              <tr class="matrix-add-row-interface">
                <td><input type="text" id="matrix-row-search-${FIELD_ID}" data-field-id="${FIELD_ID}" value="Solar lamps"></td>
              </tr>
            </tbody></table>
            <div id="matrix-search-results-${FIELD_ID}">
              <div class="matrix-other-option" data-field-id="${FIELD_ID}" data-custom-label="Solar lamps">Add "Solar lamps"</div>
            </div>
          </div>
        `;
        matrixHandler.setupEventListeners();
        const dropdown = document.getElementById(`matrix-search-results-${FIELD_ID}`);
        const other = dropdown.querySelector('.matrix-other-option');
        other.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
        expect(dropdown.classList.contains('hidden')).toBe(false);
        document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
        expect(dropdown.classList.contains('hidden')).toBe(true);
    });
});
