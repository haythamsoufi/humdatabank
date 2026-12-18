/**
 * What plugin entry-form scripts rely on from core.
 *
 * The Global Award activation script (and any plugin script loaded through
 * get_entry_form_assets) reads these names from the page. They are not exported
 * APIs, so a refactor in core can break a plugin without any plugin file changing.
 * These checks fail first. The list is in plugins/README.md ("Entry-form scripts").
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, it, expect } from 'vitest';

const read = (relative) => readFileSync(path.resolve(relative), 'utf8');

describe('entry form markup the plugins read', () => {
    const template = read('app/templates/forms/entry_form/entry_form.html');

    it('marks items with data-entry-style and sections with data-entry-render / data-entry-key', () => {
        expect(template).toContain('data-entry-style="{{ _entry_style }}"');
        expect(template).toContain('data-entry-render="{{ section.config.get(\'entry_render\') }}"');
        expect(template).toContain('data-entry-key="{{ section.config.get(\'entry_key\')|e }}"');
    });

    it('renders the add button label inside .repeat-add-entry-btn__main span', () => {
        expect(template).toContain('<span class="repeat-add-entry-btn__main">');
    });

    it('loads plugin scripts after the core form scripts', () => {
        const core = template.indexOf("static_url('js/forms/main.js')");
        const plugin = template.indexOf("plugin_form_assets if asset.kind == 'script'");
        expect(plugin).toBeGreaterThan(-1);
        if (core > -1) expect(plugin).toBeGreaterThan(core);
    });
});

describe('repeat entries the plugins read', () => {
    const repeat = read('app/static/js/forms/modules/repeat-sections.js');

    it('numbers entries with data-repeat-instance and names fields repeat_<section>_<instance>_field_', () => {
        expect(repeat).toContain("setAttribute('data-repeat-instance', instanceNumber)");
        expect(repeat).toContain('`repeat_${sectionId}_${instanceNumber}_field_${fieldIndex}`');
    });

    it('never reuses an instance number that is already on the page', () => {
        expect(repeat).toContain('nextRepeatInstanceNumber');
    });

    it('does not loop while restoring saved entries', () => {
        const start = repeat.indexOf('function ensureRepeatEntryForInstance');
        expect(start).toBeGreaterThan(-1);
        const body = repeat.slice(start, start + 2500);
        expect(body).not.toMatch(/while\s*\(/);
    });
});

describe('matrix handler the plugins call', () => {
    const matrix = read('app/static/js/forms/modules/matrix-handler.js');

    it('exposes initializeMatrixContainer, which resolves when the container has restored', () => {
        expect(matrix).toMatch(/initializeMatrixContainer\s*\(\s*container\s*\)/);
    });
});
