/**
 * Global Award presentation outline: a short briefing, not a dump of every table row.
 */
import { describe, it, expect, beforeAll } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const SCRIPT = path.resolve(here, '../../../plugins/global_award/static/js/ga-analysis-export.js');

function analysisFixture() {
    const activationRows = Array.from({ length: 40 }, (_, i) => ({
        country: 'Panama',
        cycle: 'Y1Q1',
        indicator: 'People reached ' + i,
        slice: 'Overall',
        figures: '10',
    }));
    return {
        meta: { award_label: 'Sep 2026 – Sep 2027', goal: 'Reach people', cycles: ['Y1Q1'] },
        filters: { cycles: [{ slot: 'Y1Q1' }] },
        kpis: [{ label: 'Countries', value: '2' }],
        cycles: [{ slot: 'Y1Q1', country_due: '2027-01-08', approved: 1, submitted: 0, progress: 0, pending: 1, total: 2 }],
        countries: [
            { country: 'Kenya', latest_status: 'approved' },
            { country: 'Chad', latest_status: 'pending' },
        ],
        charts: [
            { id: 'reporting_by_cycle', title: 'Reporting status by cycle', section: 'overview', kind: 'stacked_bar', categories: ['Y1Q1'], series: [] },
            { id: 'logframe_sections', title: 'Reporting coverage by outcome', section: 'logframe', kind: 'stacked_bar', categories: ['Goal'], series: [] },
            { id: 'target_vs_actual', title: 'Progress against targets', section: 'logframe', kind: 'bar', categories: ['G-01'], series: [] },
            { id: 'countries_by_region', title: 'Countries by region', section: 'countries', kind: 'donut', categories: ['Africa'], series: [{ data: [2] }] },
        ],
        tables: {
            countries: { title: 'Country reporting', columns: [{ key: 'country', label: 'Country' }], rows: [{ country: 'Kenya' }, { country: 'Chad' }] },
            indicators: { title: 'Logframe indicators', columns: [{ key: 'code', label: 'Code' }], rows: [{ code: 'G-01' }] },
            activations: { title: 'Activation breakdown', columns: [{ key: 'country', label: 'Country' }], rows: activationRows },
        },
        briefing: {
            findings: ['1 of 2 Y1Q1 reports are in (1 approved, 0 submitted).', '1 countries have not started Y1Q1: Chad.'],
            reporting: { slot: 'Y1Q1', due: '2027-01-08', approved: 1, submitted: 0, progress: 0, pending: 1, total: 2, in_hand: 1, share: 0.5, share_text: '50%' },
            attention: [{ country: 'Chad', region: 'Africa', status: 'pending', bucket: 'pending', reported: 0, in_scope: 4, latest_slot: 'Y1Q1' }],
            outcomes: [{ name: 'Goal', short: 'Goal', indicators: 2, with_data: 1, coverage: 0.5, coverage_text: '50%' }],
            progress: [{ code: 'G-01', label: 'People reached', short: 'G-01 · People reached', actual_text: '250', target_text: '1,000', pct: 0.25, pct_text: '25%' }],
            scorecards: [
                { name: 'Goal', short: 'Goal', rows: [{ label: 'People reached', short: 'G-01 · People reached', actual_text: '250', target_text: '1,000', pct: 0.25, pct_text: '25%' }] },
                { name: 'Shelter', short: 'Shelter', rows: [
                    { label: 'NFI items', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'Settlement support', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'Shelter assistance', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'Technical oversight', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'Build Back Safer', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                ] },
                { name: 'Cash', short: 'Cash', rows: [
                    { label: 'NS able to deliver CVA', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'People assisted', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'Basic needs', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'Cash transferred', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                ] },
                { name: 'Food', short: 'Food', rows: [
                    { label: 'Food assistance', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'FCS', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                    { label: 'rCSI', actual_text: '1', target_text: '10', pct: 0.1, pct_text: '10%' },
                ] },
            ],
            activations: { countries: 1, named: [{ name: 'Floods', countries: 1 }] },
        },
    };
}

describe('Global Award export outline', () => {
    beforeAll(() => {
        window.GaAnalysis = {};
        // The file is an IIFE that writes GaAnalysis.export.
        // eslint-disable-next-line no-eval
        window.eval(fs.readFileSync(SCRIPT, 'utf8'));
    });

    it('builds a short briefing for the presentation and leaves tables out', () => {
        const blocks = window.GaAnalysis.export.buildOutline(analysisFixture(), {
            ui: {},
            selected: [],
            includeTables: false,
            deck: true,
        });
        const types = blocks.map((block) => block.type);
        expect(types).toContain('cover');
        expect(types).toContain('combo');
        expect(types).toContain('brief');
        expect(types).not.toContain('table');
        expect(types).toContain('section');
        expect(blocks.length).toBeLessThan(20);
        expect(blocks.some((block) => block.type === 'section' && block.title === 'Overview')).toBe(true);
        expect(blocks.some((block) => block.element.querySelector('.gai-kpis') && !block.element.querySelector('.gai-findings'))).toBe(true);
        expect(blocks.some((block) => block.title === 'Headline figures' && block.element.querySelector('.gai-kpis'))).toBe(true);
        expect(blocks.some((block) => (block.element.textContent || '').indexOf('Headline figures') !== -1)).toBe(true);
        expect(blocks.some((block) => block.element.querySelector('.gai-brief__stats') && block.element.querySelector('.gai-calendar'))).toBe(true);
        expect(blocks.some((block) => (block.element.textContent || '').indexOf('Reporting calendar') !== -1)).toBe(true);
        expect(blocks.filter((block) => block.type !== 'cover').every((block) => !!block.section)).toBe(true);
        expect(blocks.some((block) => block.element.querySelector('.gai-outcomes'))).toBe(true);
        expect(blocks.some((block) => block.element.querySelector('.gai-progress-list'))).toBe(true);
        expect(blocks.some((block) => block.spec && block.spec.id === 'countries_by_region')).toBe(true);
        expect(blocks.some((block) => block.title === 'Reporting status by cycle')).toBe(false);
        const scorecardSlides = blocks.filter((block) => block.title === 'Progress by outcome');
        expect(scorecardSlides.length).toBeGreaterThan(1);
        expect(scorecardSlides.every((block) => block.element.querySelectorAll('.gai-scorecard').length <= 4)).toBe(true);
        expect(scorecardSlides.some((block) => (block.element.textContent || '').indexOf('rCSI') !== -1)).toBe(true);
    });

    it('adds appendix tables only when the report asks for them', () => {
        const blocks = window.GaAnalysis.export.buildOutline(analysisFixture(), {
            ui: {},
            selected: [],
            includeTables: true,
            tableRows: { indicators: 5, countries: 18, activations: 4 },
        });
        const tables = blocks.filter((block) => block.type === 'table');
        expect(tables.length).toBeGreaterThan(3);
        expect(tables.some((block) => String(block.title).indexOf('Activation breakdown') === 0)).toBe(true);
        expect(tables.every((block) => block.element.querySelector('colgroup col'))).toBe(true);
    });
});
