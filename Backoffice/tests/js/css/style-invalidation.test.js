import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const CSS_ROOTS = [
    path.join(ROOT, 'app/static/css'),
    path.join(ROOT, 'app/static/libs/ag-grid/ag-grid-common-styles.css'),
];

function cssFiles(entry) {
    const stat = statSync(entry);
    if (stat.isFile()) {
        return entry.endsWith('.css') && !entry.endsWith('output.css') ? [entry] : [];
    }
    return readdirSync(entry).flatMap((name) => cssFiles(path.join(entry, name)));
}

function selectorsOf(css) {
    return css
        .replace(/\/\*[\s\S]*?\*\//g, '')
        .split('}')
        .map((block) => block.split('{')[0].trim())
        .filter(Boolean)
        .flatMap((selector) => selector.split(',').map((part) => part.trim()))
        .filter(Boolean);
}

function hasClassAttrInHas(selector) {
    return /:has\([^)]*\[class/.test(selector);
}

function styleAttrWithStarSubject(selector) {
    return /\[style(?:[*^$|~]?=|\s|\])/.test(selector) && /\*\s*$/.test(selector);
}

describe('style invalidation guards', () => {
    const files = CSS_ROOTS.flatMap(cssFiles);

    it('does not use :has() with a class attribute selector', () => {
        const hits = [];
        files.forEach((file) => {
            selectorsOf(readFileSync(file, 'utf8')).forEach((selector) => {
                if (hasClassAttrInHas(selector)) {
                    hits.push(`${path.relative(ROOT, file)} :: ${selector}`);
                }
            });
        });
        expect(hits).toEqual([]);
    });

    it('does not pair a style attribute selector with a universal subject', () => {
        const hits = [];
        files.forEach((file) => {
            selectorsOf(readFileSync(file, 'utf8')).forEach((selector) => {
                if (styleAttrWithStarSubject(selector)) {
                    hits.push(`${path.relative(ROOT, file)} :: ${selector}`);
                }
            });
        });
        expect(hits).toEqual([]);
    });

    it('hides the collapsed header border while the entry pin line is drawn', () => {
        const css = readFileSync(path.join(ROOT, 'app/static/css/page-header-toolbar.css'), 'utf8');
        expect(css).toMatch(
            /\.fb-toolbar-header\.page-header\.is-collapsed\.is-entry-header-pinning\s*\{[^}]*border-bottom-color:\s*transparent;[^}]*transition-property:\s*none\s*!important;/s
        );
    });

    it('collapses the toolbar divider without resetting its colour to currentColor', () => {
        const css = readFileSync(path.join(ROOT, 'app/static/css/page-header-toolbar.css'), 'utf8');
        expect(css).not.toMatch(/\.page-header__toolbar[^{]*\{[^}]*border-top:\s*0;/s);
        expect(css).toMatch(/\.fb-toolbar-header\.is-collapsed \.page-header__toolbar\s*\{[^}]*border-top-width:\s*0;/s);
    });

    it('hides the toolbar divider while the entry pin line is drawn', () => {
        const css = readFileSync(path.join(ROOT, 'app/static/css/page-header-toolbar.css'), 'utf8');
        expect(css).toMatch(
            /\.fb-toolbar-header\.is-entry-header-pinning\.is-entry-divider-pending \.page-header__toolbar\s*\{[^}]*border-top-width:\s*0;/s
        );
    });
});
