/**
 * Default value in the item modal's Data properties.
 *
 * It is a property of the data type (number, percentage), so it must show for a field
 * whether or not a standard indicator is linked, and never for other types.
 */
import { describe, it, expect, beforeEach } from 'vitest';

import '../../../app/static/js/form_builder/modules/utils.js';
import { PropertiesMixin } from '../../../app/static/js/form_builder/modules/modal/properties.js';

function mount() {
    document.body.innerHTML = `
        <div id="item-modal">
          <select id="item-question-type-select">
            <option value="text">Text</option>
            <option value="number">Number</option>
            <option value="percentage">Percentage</option>
            <option value="yesno">Yes / No</option>
            <option value="single_choice">Single choice</option>
          </select>
          <div id="item-default-value-row" style="display: none">
            <input type="text" name="default_value" id="item-default-value">
          </div>
        </div>
    `;
}

function host(overrides = {}) {
    return {
        modalElement: document.getElementById('item-modal'),
        currentQuestionType: null,
        ...overrides,
    };
}

const select = () => document.getElementById('item-question-type-select');
const row = () => document.getElementById('item-default-value-row');
const input = () => document.getElementById('item-default-value');
const run = (ctx, itemType = 'question') => PropertiesMixin.ensureDefaultValueField.call(ctx, itemType);

describe('ensureDefaultValueField', () => {
    beforeEach(mount);

    it.each(['number', 'percentage'])('shows for a %s field', (type) => {
        select().value = type;
        run(host());
        expect(row().style.display).toBe('');
        expect(input().disabled).toBe(false);
    });

    it.each(['text', 'yesno', 'single_choice'])('is hidden, cleared and disabled for a %s field', (type) => {
        input().value = '5';
        select().value = type;
        run(host());
        expect(row().style.display).toBe('none');
        expect(input().value).toBe('');
        expect(input().disabled).toBe(true);
    });

    it('is hidden for items that are not data fields', () => {
        select().value = 'number';
        run(host(), 'matrix');
        expect(row().style.display).toBe('none');
        expect(input().disabled).toBe(true);
    });

    it('applies the saved value once the type allows it, and only once', () => {
        select().value = 'number';
        const ctx = host({ _pendingDefaultValue: '[people_total]' });
        run(ctx);
        expect(input().value).toBe('[people_total]');
        expect(ctx._pendingDefaultValue).toBeUndefined();

        input().value = 'edited';
        run(ctx);
        expect(input().value).toBe('edited');
    });

    it('drops a pending value when the type cannot carry a default', () => {
        select().value = 'text';
        const ctx = host({ _pendingDefaultValue: '7' });
        run(ctx);
        expect(input().value).toBe('');
        expect(ctx._pendingDefaultValue).toBeUndefined();
    });

    it('falls back to the current question type when the select has no value', () => {
        select().innerHTML = '';
        run(host({ currentQuestionType: 'percentage' }));
        expect(row().style.display).toBe('');
    });

    it('keeps the value when the user switches between number and percentage', () => {
        select().value = 'number';
        run(host());
        input().value = '10';
        select().value = 'percentage';
        run(host());
        expect(input().value).toBe('10');
    });
});
