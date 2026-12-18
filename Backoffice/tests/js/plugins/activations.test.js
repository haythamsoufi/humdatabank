/**
 * Activation slices keep saved figures, ignore non-numeric matrix cells,
 * and do not reinitialise the overall table.
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, it, expect, beforeAll, afterAll, vi } from 'vitest';

const SCRIPT = readFileSync(
    path.resolve('plugins/global_award/static/js/activations.js'),
    'utf8',
);

const MATRIX_CONFIG = JSON.stringify({
    columns: [
        { name: 'm1_actual', type: 'number_whole' },
        { name: 'note', type: 'text' },
    ],
});

function formHtml() {
    return `
        <form id="entry">
            <div data-entry-style="activation_gate">
                <input type="radio" name="field_value[9]" value="yes" checked>
            </div>
            <div data-entry-key="activation-list" style="display:none">
                <div class="repeat-entry" data-repeat-instance="2">
                    <div data-entry-style="activation_name">
                        <input type="text" name="repeat_9_2_field_0" value="">
                        <input type="text" name="repeat_9_2_field_0" value="Floods">
                    </div>
                </div>
            </div>
            <div data-entry-style="activation_store"><textarea id="store"></textarea></div>
            <div data-item-id="1" data-entry-style="activation_split">
                <div class="matrix-container" id="overall" data-field-id="1" data-matrix-config='${MATRIX_CONFIG}'>
                    <table><tbody id="matrix-tbody-1">
                        <tr>
                            <td><input data-cell-key="Total_m1_actual" value="10"></td>
                            <td><input data-cell-key="Total_note" value="context"></td>
                            <td><input data-cell-key="Total_Total" value="99"></td>
                        </tr>
                    </tbody></table>
                    <input type="hidden" name="field_value[1]" id="matrix-data-1" value="">
                    <span id="widget-12"></span>
                    <select data-field-id="1"></select>
                    <select data-field-id="12"></select>
                    <label for="matrix-row-search-1"></label>
                </div>
            </div>
            <button type="submit" name="action" value="save">Save</button>
            <button type="submit" name="action" value="submit">Submit</button>
        </form>
    `;
}

function storeText() {
    return JSON.parse(document.getElementById('store').value);
}

describe('activation list before repeat entries exist', () => {
    beforeAll(() => {
        vi.useFakeTimers();
        document.body.innerHTML = `
            <div data-entry-style="activation_gate">
                <input type="radio" value="yes" checked>
            </div>
            <div data-entry-key="activation-list">
                <div class="form-item-block" data-entry-style="activation_name">
                    <input type="text" name="field_value[1810]" value="qwe">
                </div>
            </div>
            <div data-entry-style="activation_store"><textarea id="store">{"names":[{"id":"1","name":"qwe"}],"fields":{}}</textarea></div>
        `;
        window.eval(SCRIPT);
    });

    afterAll(() => {
        vi.useRealTimers();
    });

    it('leaves the name field in place and does not rewrite the saved store', () => {
        expect(document.querySelector('[data-entry-style="activation_name"]')).not.toBeNull();
        expect(document.querySelector('[data-entry-style="activation_name"] input').value).toBe('qwe');
        expect(JSON.parse(document.getElementById('store').value).names[0].name).toBe('qwe');
    });
});

describe('activation slices', () => {
    const releaseInits = [];

    beforeAll(async () => {
        vi.useFakeTimers();
        document.body.innerHTML = formHtml();
        document.getElementById('store').value = JSON.stringify({
            names: [{ id: '2', name: 'Floods' }],
            fields: {
                1: {
                    non_activation: { Total_m1_actual: 4, Total_note: 'x', Total_Total: 1, only_saved: 8 },
                    activations: { 2: { Total_m1_actual: 6, Total_note: 'y', Total_Total: 100, only_saved: 9 } },
                },
            },
        });
        const inited = [];
        window.matrixHandler = {
            initializeMatrixContainer(container) {
                inited.push(container.getAttribute('data-field-id'));
                return new Promise((resolve) => {
                    releaseInits.push(resolve);
                });
            },
        };
        window.__initedSliceIds = inited;
        window.eval(SCRIPT);
        await Promise.resolve();
    });

    afterAll(() => {
        releaseInits.splice(0).forEach((release) => release());
        vi.useRealTimers();
        delete window.matrixHandler;
        delete window.__initedSliceIds;
    });

    it('keeps saved cells that are not in the DOM yet and does not init the overall matrix', () => {
        const stored = storeText();
        expect(stored.fields['1'].activations['2'].only_saved).toBe(9);
        expect(stored.fields['1'].non_activation.only_saved).toBe(8);
        expect(stored.names.map((row) => row.name)).toContain('Floods');
        expect(window.__initedSliceIds).toEqual(expect.arrayContaining(['1__non_activation', '1__2']));
        expect(window.__initedSliceIds).not.toContain('1');
        expect(document.querySelector('[data-slice="2"] [data-cell-key="Total_m1_actual"]').value).toBe('6');
        expect(document.querySelector('.ga-activation-error')).toBeNull();
    });

    it('rewrites field ids without eating a longer id', () => {
        const slice = document.querySelector('[data-slice="2"] .matrix-container');
        expect(slice.querySelector('span').id).toBe('widget-12');
        expect(slice.querySelector('select[data-field-id="12"]')).not.toBeNull();
        expect(slice.getAttribute('data-field-id')).toBe('1__2');
        expect(slice.querySelector('tbody').id).toBe('matrix-tbody-1__2');
        expect(slice.querySelector('label').getAttribute('for')).toBe('matrix-row-search-1__2');
        expect(slice.querySelector('input[type="hidden"]').hasAttribute('name')).toBe(false);
        expect(document.querySelector('#overall input[type="hidden"]').getAttribute('name')).toBe('field_value[1]');
    });

    it('does not copy an empty twin over a name while the page is hidden', () => {
        const inputs = document.querySelectorAll('[data-entry-style="activation_name"] input');
        expect(inputs[0].value).toBe('');
        expect(inputs[1].value).toBe('Floods');
    });

    it('keeps the slice when the name is cleared, and blocks Enter on submit', async () => {
        releaseInits.splice(0).forEach((release) => release());
        await Promise.resolve();
        await vi.advanceTimersByTimeAsync(1600);

        const inputs = document.querySelectorAll('[data-entry-style="activation_name"] input');
        inputs.forEach((input) => {
            input.value = '';
        });
        document.body.dispatchEvent(new Event('input', { bubbles: true }));
        await vi.advanceTimersByTimeAsync(250);

        const sliceInput = document.querySelector('[data-slice="2"] [data-cell-key="Total_m1_actual"]');
        expect(sliceInput).not.toBeNull();
        expect(sliceInput.value).toBe('6');
        expect(document.querySelector('[data-slice="2"] .ga-activation-slice__title').textContent).toBe('Untitled activation');

        inputs.forEach((input) => {
            input.value = 'Floods';
        });
        sliceInput.value = '1';
        document.body.dispatchEvent(new Event('input', { bubbles: true }));
        await vi.advanceTimersByTimeAsync(250);
        expect(document.querySelector('.ga-activation-error')).not.toBeNull();

        const form = document.getElementById('entry');
        const submit = form.querySelector('button[value="submit"]');
        submit.focus();
        const blocked = new Event('submit', { bubbles: true, cancelable: true });
        Object.defineProperty(blocked, 'submitter', { value: submit });
        form.dispatchEvent(blocked);
        expect(blocked.defaultPrevented).toBe(true);

        const save = form.querySelector('button[value="save"]');
        save.focus();
        const draft = new Event('submit', { bubbles: true, cancelable: true });
        Object.defineProperty(draft, 'submitter', { value: save });
        form.dispatchEvent(draft);
        expect(draft.defaultPrevented).toBe(false);
    });
});
