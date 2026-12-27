import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
    vi.resetModules();
    vi.unstubAllGlobals();
    document.body.innerHTML = '';
    document.documentElement.style.removeProperty('--pinned-page-header-height');
});

function stubFrames() {
    const frames = [];
    vi.stubGlobal('requestAnimationFrame', (callback) => frames.push(callback));
    return () => frames.splice(0).forEach((callback) => callback());
}

function stubAnimate() {
    const animations = [];
    Element.prototype.animate = function animate(keyframes, options) {
        const anim = {
            keyframes,
            options,
            effect: { getComputedTiming: () => ({ progress: 0.5 }) },
            cancel() {},
            onfinish: null,
        };
        animations.push(anim);
        return anim;
    };
    return animations;
}

it('clips only the part of the form above the pinned toolbar boundary as the page scrolls', async () => {
    document.body.innerHTML = `
        <main class="admin-scroll-main" style="overflow-y: auto">
            <div class="entry-form-root">
                <div class="page-header-collapse-sentinel"></div>
                <header class="fb-toolbar-header"></header>
                <div id="main-form-area"></div>
            </div>
        </main>`;
    const main = document.querySelector('main');
    const header = document.querySelector('header');
    const form = document.getElementById('main-form-area');
    const flushFrames = stubFrames();
    let updateIntersection;
    let formTop = 140;
    header.getBoundingClientRect = () => ({ bottom: 118, height: 62, top: 56, width: 800 });
    header.getClientRects = () => [{ bottom: 118, height: 62 }];
    form.getClientRects = () => [{ top: formTop }];
    form.getBoundingClientRect = () => ({ top: formTop });

    vi.stubGlobal('IntersectionObserver', class {
        constructor(callback) { updateIntersection = callback; }
        observe() {}
        unobserve() {}
        disconnect() {}
    });

    await import('../../../app/static/js/core/page-header-collapse.js');
    updateIntersection([{ isIntersecting: false }]);
    flushFrames();
    expect(form.style.clipPath).toBe('');
    expect(form.classList.contains('has-header-clip')).toBe(true);
    expect(main.classList.contains('has-pinned-page-header')).toBe(true);
    expect(document.documentElement.style.getPropertyValue('--pinned-page-header-height')).toBe('');
    expect(main.style.getPropertyValue('--pinned-page-header-height')).toBe('62px');

    formTop = 70;
    main.dispatchEvent(new Event('scroll'));
    flushFrames();
    expect(form.style.clipPath).toBe('inset(48px -100vmax -100vmax)');

    formTop = -52;
    main.dispatchEvent(new Event('scroll'));
    flushFrames();
    expect(form.style.clipPath).toBe('inset(170px -100vmax -100vmax)');

    updateIntersection([{ isIntersecting: true }]);
    flushFrames();
    expect(form.style.clipPath).toBe('inset(170px -100vmax -100vmax)');

    formTop = 140;
    main.dispatchEvent(new Event('scroll'));
    flushFrames();
    expect(form.style.clipPath).toBe('');
    expect(main.classList.contains('has-pinned-page-header')).toBe(false);
});

it('reverses an entry collapse from the painted header height', async () => {
    document.body.innerHTML = `
        <main class="admin-scroll-main" style="overflow-y: auto">
            <div class="page-header-style-root">
                <div class="entry-form-root">
                    <div class="page-header-collapse-sentinel"></div>
                    <header class="fb-toolbar-header"></header>
                    <div id="section-navigation-sidebar"></div>
                    <div id="entry-form-sidebar-resizer"></div>
                    <div id="main-form-area"></div>
                </div>
            </div>
        </main>`;
    const header = document.querySelector('header');
    const form = document.getElementById('main-form-area');
    const sidebar = document.getElementById('section-navigation-sidebar');
    stubFrames();
    const animations = stubAnimate();
    let updateIntersection;
    header.dataset.collapsedHeight = '62';
    header.getClientRects = () => [{ height: 114 }];
    header.getBoundingClientRect = () => {
        const locked = parseFloat(header.style.height) || 0;
        const height = locked || (header.classList.contains('is-collapsed') ? 62 : 114);
        return { top: 56, bottom: 56 + height, height, width: 800, left: 0, right: 800 };
    };
    form.getClientRects = () => [{ top: 180 }];
    form.getBoundingClientRect = () => ({ top: 180 });

    vi.stubGlobal('IntersectionObserver', class {
        constructor(callback) { updateIntersection = callback; }
        observe() {}
        unobserve() {}
        disconnect() {}
    });
    vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, addEventListener() {} }));

    await import('../../../app/static/js/core/page-header-collapse.js');
    updateIntersection([{ isIntersecting: false }]);

    const clipAnim = animations.find((anim) => anim.keyframes[0] && anim.keyframes[0].clipPath);
    const shiftAnims = animations.filter((anim) => (
        anim.keyframes[0] && String(anim.keyframes[0].transform || '').startsWith('translateY')
    ));
    expect(clipAnim).toBeTruthy();
    expect(header.classList.contains('is-header-pinning')).toBe(true);
    expect(document.querySelector('.entry-form-root').classList.contains('is-entry-header-shifting')).toBe(true);
    expect(shiftAnims.length).toBeGreaterThanOrEqual(2);
    expect(shiftAnims[0].keyframes[1].transform).toMatch(/translateY\(-/);
    expect(shiftAnims[1].keyframes[0].transform).toBe(shiftAnims[0].keyframes[0].transform);
    expect(shiftAnims[1].keyframes[1].transform).toBe(shiftAnims[0].keyframes[1].transform);
    expect(document.documentElement.style.getPropertyValue('--pinned-page-header-height')).toBe('');

    updateIntersection([{ isIntersecting: true }]);
    const reverseClip = [...animations].reverse().find((anim) => anim.keyframes[0] && anim.keyframes[0].clipPath);
    expect(reverseClip.keyframes[0].clipPath).not.toBe('inset(0 0 0px 0)');
    const reverseClipBottom = String(reverseClip.keyframes[0].clipPath).match(/inset\(\s*[\d.]+(?:px)?\s+[\d.]+(?:px)?\s+([\d.]+)px/);
    expect(reverseClipBottom).toBeTruthy();
    expect(parseFloat(reverseClipBottom[1])).toBeCloseTo(26, 0);
});

it('keeps the entry toolbar divider hidden until the pin edge clears it', async () => {
    document.body.innerHTML = `
        <main class="admin-scroll-main" style="overflow-y: auto">
            <div class="page-header-style-root">
                <div class="entry-form-root">
                    <div class="page-header-collapse-sentinel"></div>
                    <header class="fb-toolbar-header">
                        <div class="page-header__toolbar"></div>
                    </header>
                    <div id="main-form-area"></div>
                </div>
            </div>
        </main>`;
    const header = document.querySelector('header');
    const toolbar = document.querySelector('.page-header__toolbar');
    const form = document.getElementById('main-form-area');
    const flushFrames = stubFrames();
    let progress = 0.5;
    const animations = [];
    Element.prototype.animate = function animate(keyframes, options) {
        const anim = {
            keyframes,
            options,
            effect: { getComputedTiming: () => ({ progress }) },
            cancel() {},
            onfinish: null,
        };
        animations.push(anim);
        return anim;
    };
    let updateIntersection;
    header.dataset.collapsedHeight = '62';
    header.getClientRects = () => [{ height: 114 }];
    header.getBoundingClientRect = () => {
        const locked = parseFloat(header.style.height) || 0;
        const height = locked || (header.classList.contains('is-collapsed') ? 62 : 114);
        return { top: 56, bottom: 56 + height, height, width: 800, left: 0, right: 800 };
    };
    toolbar.getBoundingClientRect = () => ({ top: 150, bottom: 182, height: 32, width: 800, left: 0, right: 800 });
    form.getClientRects = () => [{ top: 180 }];
    form.getBoundingClientRect = () => ({ top: 180 });

    vi.stubGlobal('IntersectionObserver', class {
        constructor(callback) { updateIntersection = callback; }
        observe() {}
        unobserve() {}
        disconnect() {}
    });
    vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, addEventListener() {} }));

    await import('../../../app/static/js/core/page-header-collapse.js');
    updateIntersection([{ isIntersecting: false }]);
    updateIntersection([{ isIntersecting: true }]);
    progress = 0;

    expect(header.classList.contains('is-entry-header-pinning')).toBe(true);
    expect(header.classList.contains('is-entry-divider-pending')).toBe(true);

    progress = 0;
    flushFrames();
    expect(header.classList.contains('is-entry-divider-pending')).toBe(true);

    progress = 0.8;
    flushFrames();
    expect(header.classList.contains('is-entry-divider-pending')).toBe(false);
});

it('keeps a collapse spacer so a short page cannot snap the header open again', async () => {
    document.body.innerHTML = `
        <main class="admin-scroll-main" style="overflow-y: auto">
            <div class="page-header-collapse-sentinel"></div>
            <header class="fb-toolbar-header"></header>
        </main>`;
    const header = document.querySelector('header');
    let updateIntersection;
    header.dataset.collapsedHeight = '45';
    header.getClientRects = () => [{ height: 140 }];
    header.getBoundingClientRect = () => {
        const locked = parseFloat(header.style.height) || 0;
        const height = locked || (header.classList.contains('is-collapsed') ? 45 : 140);
        return { top: 56, bottom: 56 + height, height, width: 800, left: 0, right: 800 };
    };

    vi.stubGlobal('IntersectionObserver', class {
        constructor(callback) { updateIntersection = callback; }
        observe() {}
        unobserve() {}
        disconnect() {}
    });
    vi.stubGlobal('matchMedia', (query) => ({
        matches: String(query).includes('prefers-reduced-motion'),
        addListener() {},
        addEventListener() {},
    }));

    await import('../../../app/static/js/core/page-header-collapse.js');
    updateIntersection([{ isIntersecting: false }]);

    const spacer = document.querySelector('.page-header-collapse-spacer');
    expect(header.classList.contains('is-collapsed')).toBe(true);
    expect(spacer).toBeTruthy();
    expect(spacer.style.height).toBe('95px');

    updateIntersection([{ isIntersecting: true }]);
    expect(header.classList.contains('is-collapsed')).toBe(false);
    expect(spacer.style.height).toBe('0px');
});

it('does not drop the live header height lock while measuring a collapse', async () => {
    document.body.innerHTML = `
        <main class="admin-scroll-main" style="overflow-y: auto">
            <div class="page-header-collapse-sentinel"></div>
            <header class="fb-toolbar-header"></header>
        </main>`;
    const header = document.querySelector('header');
    stubAnimate();
    let updateIntersection;
    let sawUnlockedCollapsedMeasure = false;
    header.dataset.collapsedHeight = '45';
    header.getClientRects = () => [{ height: 140 }];
    header.getBoundingClientRect = () => {
        if (header.classList.contains('is-collapsed') && header.style.height === '') {
            sawUnlockedCollapsedMeasure = true;
        }
        const locked = parseFloat(header.style.height) || 0;
        const height = locked || (header.classList.contains('is-collapsed') ? 45 : 140);
        return { top: 56, bottom: 56 + height, height, width: 800, left: 0, right: 800 };
    };

    vi.stubGlobal('IntersectionObserver', class {
        constructor(callback) { updateIntersection = callback; }
        observe() {}
        unobserve() {}
        disconnect() {}
    });
    vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, addEventListener() {} }));

    await import('../../../app/static/js/core/page-header-collapse.js');
    updateIntersection([{ isIntersecting: false }]);

    expect(header.classList.contains('is-collapsed')).toBe(true);
    expect(header.classList.contains('is-header-pinning')).toBe(true);
    expect(sawUnlockedCollapsedMeasure).toBe(false);
    expect(header.style.height).toBe('140px');
});
