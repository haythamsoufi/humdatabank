import { expect, it, vi } from 'vitest';

it('clips only the part of the form above the pinned toolbar boundary as the page scrolls', async () => {
    document.body.innerHTML = `
        <main style="overflow-y: auto">
            <div class="entry-form-root">
                <div class="page-header-collapse-sentinel"></div>
                <header class="fb-toolbar-header"></header>
                <div id="main-form-area"></div>
            </div>
        </main>`;
    const main = document.querySelector('main');
    const header = document.querySelector('header');
    const form = document.getElementById('main-form-area');
    const property = '--entry-form-content-clip';
    const frames = [];
    let updateIntersection;
    let formTop = 140;
    header.getBoundingClientRect = () => ({ bottom: 118, height: 62 });
    form.getClientRects = () => [{ top: formTop }];
    form.getBoundingClientRect = () => ({ top: formTop });

    vi.stubGlobal('requestAnimationFrame', (callback) => frames.push(callback));
    vi.stubGlobal('IntersectionObserver', class {
        constructor(callback) { updateIntersection = callback; }
        observe() {}
        disconnect() {}
    });
    const flushFrames = () => frames.splice(0).forEach((callback) => callback());

    try {
        await import('../../../app/static/js/core/page-header-collapse.js');
        updateIntersection([{ isIntersecting: false }]);
        flushFrames();
        expect(form.style.getPropertyValue(property)).toBe('');

        formTop = 70;
        main.dispatchEvent(new Event('scroll'));
        flushFrames();
        expect(form.style.getPropertyValue(property)).toBe('inset(48px -100vmax -100vmax)');

        formTop = -52;
        main.dispatchEvent(new Event('scroll'));
        flushFrames();
        expect(form.style.getPropertyValue(property)).toBe('inset(170px -100vmax -100vmax)');

        updateIntersection([{ isIntersecting: true }]);
        flushFrames();
        expect(form.style.getPropertyValue(property)).toBe('');
    } finally {
        vi.unstubAllGlobals();
        document.body.innerHTML = '';
    }
});
