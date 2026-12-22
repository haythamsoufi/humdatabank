/**
 * Subsection collapse must keep working after the entry-form layout pass.
 * Layout used to clone subsection nodes, which copied
 * data-collapsible-initialized and dropped the original toggle wiring.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

vi.mock('../../../app/static/js/forms/modules/debug.js', () => ({
    debugLog: vi.fn(),
    debugWarn: vi.fn(),
    debugError: vi.fn(),
}));
vi.mock('../../../app/static/js/forms/modules/data-availability.js', () => ({
    initDataAvailability: vi.fn(),
}));
vi.mock('../../../app/static/js/forms/modules/disability-questions.js', () => ({
    initDisabilityQuestions: vi.fn(),
}));
vi.mock('../../../app/static/js/forms/modules/formatting.js', () => ({
    setupNumberInputFormatting: vi.fn(),
}));

function mountSectionWithSubsection() {
    document.body.innerHTML = `
      <div id="sections-container">
        <div id="section-container-10" data-collapsible-id="10" data-aes-id="99">
          <h3>
            Parent
            <button type="button" class="collapse-toggle" aria-expanded="true">
              <i class="fas fa-chevron-up"></i>
            </button>
          </h3>
          <div id="collapsible-content-10" data-collapsible-content>
            <div class="form-item-block" data-item-id="1" data-layout-width="12">
              <input type="text" name="field_value[1]" value="parent">
            </div>
            <div id="section-container-11" data-collapsible-id="11" data-aes-id="99">
              <h4>
                Subsection
                <button type="button" class="collapse-toggle" aria-expanded="true">
                  <i class="fas fa-chevron-up"></i>
                </button>
              </h4>
              <div id="collapsible-content-sub-11" data-collapsible-content>
                <div class="form-item-block" data-item-id="2" data-layout-width="12">
                  <input type="text" name="field_value[2]" value="child">
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    `;
}

async function loadModules() {
    vi.resetModules();
    await import('../../../app/static/js/forms/modules/collapsible.js');
    return import('../../../app/static/js/forms/modules/layout.js');
}

describe('entry form subsection collapse', () => {
    beforeEach(() => {
        localStorage.clear();
        window.innerWidth = 1400;
        mountSectionWithSubsection();
    });

    afterEach(() => {
        document.body.innerHTML = '';
        localStorage.clear();
    });

    it('collapses and expands a subsection after layout rebuilds the parent section', async () => {
        const { initLayout } = await loadModules();
        window.initializeAllCollapsibles();
        initLayout();
        window.initializeAllCollapsibles();

        const subsection = document.getElementById('section-container-11');
        const button = subsection.querySelector(':scope > h4 > .collapse-toggle');
        const content = subsection.querySelector(':scope > [data-collapsible-content]');

        expect(subsection).toBeTruthy();
        expect(button.getAttribute('data-collapsible-initialized')).toBe('true');

        button.click();
        expect(button.getAttribute('aria-expanded')).toBe('false');

        await vi.waitFor(() => {
            expect(content.style.display).toBe('none');
        });

        button.click();
        expect(button.getAttribute('aria-expanded')).toBe('true');
        expect(content.style.display).not.toBe('none');
    });

    it('expands collapsed ancestors so a hidden question can be revealed', async () => {
        await loadModules();
        window.initializeAllCollapsibles();

        const parent = document.getElementById('section-container-10');
        const subsection = document.getElementById('section-container-11');
        parent.querySelector(':scope > h3 > .collapse-toggle').click();
        await vi.waitFor(() => {
            expect(parent.querySelector(':scope > [data-collapsible-content]').style.display).toBe('none');
        });

        const field = subsection.querySelector('.form-item-block[data-item-id="2"]');
        const { expandCollapsibleAncestors } = await import('../../../app/static/js/forms/modules/collapsible.js');
        expect(expandCollapsibleAncestors(field)).toBe(true);
        expect(parent.querySelector(':scope > h3 > .collapse-toggle').getAttribute('aria-expanded')).toBe('true');
        expect(parent.querySelector(':scope > [data-collapsible-content]').style.display).not.toBe('none');
    });

    it('still toggles a subsection whose node was cloned after initialization', async () => {
        await loadModules();
        window.initializeAllCollapsibles();

        const original = document.getElementById('section-container-11');
        const clone = original.cloneNode(true);
        original.replaceWith(clone);

        const button = clone.querySelector(':scope > h4 > .collapse-toggle');
        const content = clone.querySelector(':scope > [data-collapsible-content]');
        button.click();

        expect(button.getAttribute('aria-expanded')).toBe('false');
        await vi.waitFor(() => {
            expect(content.style.display).toBe('none');
        });
    });
});
