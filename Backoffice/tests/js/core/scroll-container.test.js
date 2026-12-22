/**
 * Section-nav clicks must land on the start of a section.
 * The previous "scroll the nearest edge into view" path aligned a tall
 * section's bottom with the viewport, which left the heading in the middle.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { getScrollableContainer, scrollElementToStart } from '../../../app/static/js/core/scroll-container.js';

function rect(top, bottom) {
    return () => ({
        top,
        bottom,
        left: 0,
        right: 100,
        width: 100,
        height: bottom - top,
        x: 0,
        y: top,
        toJSON() { return this; },
    });
}

describe('scrollElementToStart', () => {
    let scrollCalls;

    beforeEach(() => {
        scrollCalls = [];
        document.body.innerHTML = '';
    });

    afterEach(() => {
        document.body.innerHTML = '';
    });

    it('aligns a tall section below the fold to its top, not its bottom', () => {
        const main = document.createElement('main');
        main.className = 'admin-scroll-main';
        main.style.overflowY = 'auto';
        Object.defineProperty(main, 'scrollHeight', { value: 5000, configurable: true });
        Object.defineProperty(main, 'clientHeight', { value: 800, configurable: true });
        main.scrollTop = 0;
        main.scrollTo = (opts) => { scrollCalls.push(opts); };

        const section = document.createElement('div');
        section.id = 'section-container-9';
        section.style.scrollMarginTop = '80px';
        section.getBoundingClientRect = rect(1400, 3200);
        section.getClientRects = () => [{ top: 1400, bottom: 3200 }];
        main.getBoundingClientRect = rect(56, 856);
        main.appendChild(section);
        document.body.appendChild(main);

        const didScroll = scrollElementToStart(section, { behavior: 'auto' });

        expect(didScroll).toBe(true);
        // top of section relative to main (1400 - 56) minus the 8px inset
        expect(scrollCalls).toEqual([{ top: 1336, behavior: 'auto' }]);
    });

    it('does not scroll when the section start is already at the top', () => {
        const main = document.createElement('main');
        main.className = 'admin-scroll-main';
        main.style.overflowY = 'auto';
        Object.defineProperty(main, 'scrollHeight', { value: 5000, configurable: true });
        Object.defineProperty(main, 'clientHeight', { value: 800, configurable: true });
        main.scrollTop = 200;
        main.scrollTo = (opts) => { scrollCalls.push(opts); };

        const section = document.createElement('div');
        section.style.scrollMarginTop = '80px';
        // container top 56 + 8px inset = 64
        section.getBoundingClientRect = rect(64, 900);
        section.getClientRects = () => [{ top: 64, bottom: 900 }];
        main.getBoundingClientRect = rect(56, 856);
        main.appendChild(section);
        document.body.appendChild(main);

        const didScroll = scrollElementToStart(section, { behavior: 'smooth' });

        expect(didScroll).toBe(false);
        expect(scrollCalls).toEqual([]);
    });

    it('clears a sticky top stepper when that section-nav preview is on', () => {
        const root = document.createElement('div');
        root.className = 'entry-form-root';
        root.setAttribute('data-section-nav', 'stepper');

        const sidebar = document.createElement('div');
        sidebar.id = 'section-navigation-sidebar';
        sidebar.style.position = 'sticky';
        sidebar.getBoundingClientRect = rect(56, 176);
        root.appendChild(sidebar);

        const main = document.createElement('main');
        main.className = 'admin-scroll-main';
        main.style.overflowY = 'auto';
        Object.defineProperty(main, 'scrollHeight', { value: 5000, configurable: true });
        Object.defineProperty(main, 'clientHeight', { value: 800, configurable: true });
        main.scrollTop = 0;
        main.scrollTo = (opts) => { scrollCalls.push(opts); };

        const section = document.createElement('div');
        section.getBoundingClientRect = rect(1400, 3200);
        section.getClientRects = () => [{ top: 1400, bottom: 3200 }];
        main.getBoundingClientRect = rect(56, 856);
        main.appendChild(section);
        root.appendChild(main);
        document.body.appendChild(root);

        const didScroll = scrollElementToStart(section, { behavior: 'auto' });

        expect(didScroll).toBe(true);
        // (1400 - 56) minus 8px inset minus the 120px stepper
        expect(scrollCalls).toEqual([{ top: 1216, behavior: 'auto' }]);
    });

    it('clears a pinned compact page header when jumping to a section', () => {
        const header = document.createElement('header');
        header.className = 'fb-toolbar-header page-header page-header--collapsible is-collapsed';
        header.getBoundingClientRect = rect(56, 120);

        const main = document.createElement('main');
        main.className = 'admin-scroll-main';
        main.style.overflowY = 'auto';
        Object.defineProperty(main, 'scrollHeight', { value: 5000, configurable: true });
        Object.defineProperty(main, 'clientHeight', { value: 800, configurable: true });
        main.scrollTop = 0;
        main.scrollTo = (opts) => { scrollCalls.push(opts); };

        const section = document.createElement('div');
        section.getBoundingClientRect = rect(1400, 3200);
        section.getClientRects = () => [{ top: 1400, bottom: 3200 }];
        main.getBoundingClientRect = rect(56, 856);
        main.appendChild(header);
        main.appendChild(section);
        document.body.appendChild(main);

        const didScroll = scrollElementToStart(section, { behavior: 'auto' });

        expect(didScroll).toBe(true);
        // (1400 - 56) minus 8px inset minus the 64px pinned header
        expect(scrollCalls).toEqual([{ top: 1272, behavior: 'auto' }]);
    });

    it('keeps section navigation on the page scroller when the toolbar is pinned', () => {
        const formArea = document.createElement('div');
        formArea.id = 'main-form-area';
        formArea.getClientRects = () => [{ top: 126, bottom: 826 }];

        const main = document.createElement('main');
        main.className = 'admin-scroll-main';
        main.style.overflowY = 'auto';
        Object.defineProperty(main, 'scrollHeight', { value: 5000, configurable: true });
        Object.defineProperty(main, 'clientHeight', { value: 800, configurable: true });
        main.getBoundingClientRect = rect(56, 856);
        main.scrollTo = (opts) => { scrollCalls.push(opts); };

        const header = document.createElement('header');
        header.className = 'fb-toolbar-header page-header page-header--collapsible is-collapsed';
        header.getBoundingClientRect = rect(56, 118);

        const section = document.createElement('div');
        section.getBoundingClientRect = rect(1400, 3200);
        section.getClientRects = () => [{ top: 1400, bottom: 3200 }];
        formArea.appendChild(section);
        main.append(header, formArea);
        document.body.appendChild(main);

        expect(getScrollableContainer()).toBe(main);

        const didScroll = scrollElementToStart(section, { behavior: 'auto' });

        expect(didScroll).toBe(true);
        // (1400 - 56) minus the 8px inset and the 62px sticky toolbar.
        expect(scrollCalls).toEqual([{ top: 1274, behavior: 'auto' }]);
    });
});
