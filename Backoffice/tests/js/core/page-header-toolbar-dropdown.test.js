import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
    vi.resetModules();
    document.body.innerHTML = '';
    document.documentElement.removeAttribute('data-ui-style-default');
    document.documentElement.removeAttribute('data-fb-header-style');
    delete window.__uiStylePreviewInit;
});

it('keeps header dropdown wrappers in the action row instead of mixed full-width controls', async () => {
    document.documentElement.setAttribute('data-ui-style-default', 'new');
    document.body.innerHTML = `
        <div class="ui-style-root" data-style-preview="0">
            <div class="page-header-style-root" data-fb-header-style-root data-fb-header-style="toolbar">
                <div class="executive-page-header">
                    <div class="action-controls">
                        <a href="/quality" class="professional-action-btn">Quality</a>
                        <button type="button" class="professional-action-btn" id="translations-io-btn">Import/Export</button>
                        <div class="action-dropdown" id="build-apply-wrapper">
                            <button type="button" class="professional-action-btn" id="build-apply-btn">Build &amp; Apply</button>
                            <div class="action-dropdown-menu hidden" id="build-apply-menu" role="menu">
                                <button type="button" class="action-dropdown-item">Compile Translations</button>
                            </div>
                        </div>
                        <button type="button" class="professional-action-btn" id="auto-translate-all-btn">Auto Translate All</button>
                    </div>
                </div>
                <header class="fb-toolbar-header">
                    <div class="page-header__toolbar" data-fb-header-actions-slot></div>
                </header>
            </div>
        </div>`;

    await import('../../../app/static/js/core/dashboard-style-preview.js');

    const toolbar = document.querySelector('[data-fb-header-actions-slot]');
    expect(toolbar.classList.contains('has-mixed-controls')).toBe(false);
    expect(toolbar.style.getPropertyValue('--fb-header-action-count')).toBe('4');
    expect(toolbar.querySelector('#build-apply-wrapper').parentElement).toBe(toolbar);
});

it('still treats leftover header meta as mixed controls', async () => {
    document.documentElement.setAttribute('data-ui-style-default', 'new');
    document.body.innerHTML = `
        <div class="ui-style-root" data-style-preview="0">
            <div class="page-header-style-root" data-fb-header-style-root data-fb-header-style="toolbar">
                <div class="executive-page-header">
                    <div class="title-text-group">
                        <div data-fb-header-meta>Due Date</div>
                    </div>
                    <div class="action-controls">
                        <button type="button" class="professional-action-btn" id="export-pdf-btn">Export PDF</button>
                    </div>
                </div>
                <header class="fb-toolbar-header">
                    <div class="page-header__toolbar" data-fb-header-actions-slot></div>
                </header>
            </div>
        </div>`;

    await import('../../../app/static/js/core/dashboard-style-preview.js');

    const toolbar = document.querySelector('[data-fb-header-actions-slot]');
    expect(toolbar.classList.contains('has-mixed-controls')).toBe(true);
});
