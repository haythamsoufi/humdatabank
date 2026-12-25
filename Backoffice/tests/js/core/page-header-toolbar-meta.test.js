import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
    vi.resetModules();
    document.body.innerHTML = '';
    document.documentElement.removeAttribute('data-ui-style-default');
    document.documentElement.removeAttribute('data-fb-header-style');
    delete window.__uiStylePreviewInit;
});

it('moves assignment due-date meta into the toolbar strip under the title', async () => {
    document.documentElement.setAttribute('data-ui-style-default', 'new');
    document.body.innerHTML = `
        <div class="ui-style-root" data-style-preview="0">
            <div class="page-header-style-root" data-fb-header-style-root data-fb-header-style="toolbar">
                <div class="executive-page-header">
                    <div class="title-text-group">
                        <h1 class="main-title">Switzerland - Planning 2027</h1>
                        <div data-fb-header-meta>
                            Due Date
                            <button type="button" id="completion-gap-btn">Show me what I missed</button>
                        </div>
                    </div>
                    <div class="action-controls">
                        <button type="button" class="professional-action-btn" id="export-pdf-btn">Export PDF</button>
                    </div>
                </div>
                <header class="fb-toolbar-header">
                    <div class="page-header__details" data-fb-header-details-slot></div>
                    <div class="page-header__toolbar" data-fb-header-actions-slot></div>
                </header>
            </div>
        </div>`;

    await import('../../../app/static/js/core/dashboard-style-preview.js');

    const toolbar = document.querySelector('[data-fb-header-actions-slot]');
    const details = document.querySelector('[data-fb-header-details-slot]');
    const meta = document.querySelector('[data-fb-header-meta]');
    expect(meta.parentElement).toBe(toolbar);
    expect(toolbar.firstElementChild).toBe(meta);
    expect(details.contains(meta)).toBe(false);
    expect(document.getElementById('export-pdf-btn').classList.contains('action-divider')).toBe(false);
    expect(document.getElementById('completion-gap-btn').classList.contains('action-divider')).toBe(false);

    const header = document.querySelector('.fb-toolbar-header');
    header.classList.add('is-collapsed');
    header.dispatchEvent(new CustomEvent('pageHeaderCollapse', { bubbles: true, detail: { collapsed: true } }));
    expect(meta.parentElement).toBe(details);

    header.classList.remove('is-collapsed');
    header.dispatchEvent(new CustomEvent('pageHeaderCollapse', { bubbles: true, detail: { collapsed: false } }));
    expect(meta.parentElement).toBe(toolbar);
    expect(toolbar.firstElementChild).toBe(meta);

    const append = vi.spyOn(details, 'appendChild');
    const insert = vi.spyOn(toolbar, 'insertBefore');
    header.dispatchEvent(new CustomEvent('pageHeaderCollapse', { bubbles: true, detail: { collapsed: false } }));
    expect(append).not.toHaveBeenCalled();
    expect(insert).not.toHaveBeenCalled();
    expect(meta.parentElement).toBe(toolbar);
});
