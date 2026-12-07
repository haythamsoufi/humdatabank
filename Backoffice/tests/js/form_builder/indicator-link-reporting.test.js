/**
 * Reporting options of a linked data field in the form-builder item modal.
 *
 * The standard-indicator config lives in a separate overlay. A Number / Yes-No / ...
 * field that is linked gets disaggregation, age groups and the indirect-reach /
 * disability properties. (The default value is a generic data-type property: see
 * default-value-field.test.js.) Use-name / use-definition bind the
 * item's label and description to the indicator until the user types custom text.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

import '../../../app/static/js/form_builder/modules/utils.js';
import { DataManager } from '../../../app/static/js/form_builder/modules/data-manager.js';
import { IndicatorLink } from '../../../app/static/js/form_builder/modules/items/indicator-link.js';

const DISAGG_CHOICES = [
    ['total', 'Total Only'],
    ['sex', 'By Sex'],
    ['age', 'By Age'],
    ['sex_age', 'By Sex and Age'],
];

const BANKS = [
    { id: 10, name: 'People reached', type: 'Number', unit: 'People', definition: 'People NS programmes reached.' },
    { id: 20, name: 'Staff trained', type: 'Number', unit: 'Staff' },
    { id: 30, name: 'Budget', type: 'Number', unit: 'CHF' },
    { id: 40, name: 'Volunteers insured', type: 'Yes/No', unit: '' },
];

function mountModalDom() {
    document.body.innerHTML = `
        <div id="item-modal">
          <form id="item-modal-form">
            <button type="button" id="item-link-open-btn" class="hidden">
              <i class="fas fa-link"></i>
              <span class="item-link-open-label">Link indicator</span>
            </button>
            <div id="item-question-fields">
              <textarea id="item-question-label"></textarea>
              <button type="button" class="item-link-use-name-btn item-link-bind-btn hidden" data-off-label="Use indicator name" data-on-label="Using indicator name">
                <i class="fas fa-link"></i><span class="item-link-bind-label">Use indicator name</span>
              </button>
              <textarea id="item-question-definition"></textarea>
              <button type="button" class="item-link-use-definition-btn item-link-bind-btn hidden" data-off-label="Use indicator description" data-on-label="Using indicator description">
                <i class="fas fa-link"></i><span class="item-link-bind-label">Use indicator description</span>
              </button>
            </div>
            <div id="item-indicator-link-modal" class="hidden">
              <div id="item-indicator-link-panel" data-fb-keep-enabled>
                <section id="item-indicator-link">
                  <span id="item-link-status"><i class="fas fa-unlink"></i><span data-link-status-text></span></span>
                  <input type="hidden" name="use_indicator_name" id="item-link-use-name" value="">
                  <input type="hidden" name="use_indicator_definition" id="item-link-use-definition" value="">
                  <select name="indicator_bank_id" id="item-link-bank-select"><option value="">Not linked</option></select>
                  <label id="item-link-match-type-row"><input type="checkbox" id="item-link-match-type"></label>
                  <select id="item-link-unit-filter"><option value="">All units</option></select>
                  <input type="checkbox" id="item-link-show-archived">
                  <span id="item-link-count"></span>
                  <p id="item-link-empty-hint"></p>
                  <div id="item-link-warning" class="hidden"><span data-link-warning-text></span></div>
                  <div id="item-link-switch-notice" class="hidden"><span data-link-switch-text></span></div>
                  <div id="item-link-preview" class="hidden">
                    <p id="item-link-preview-name"></p>
                    <div id="item-link-preview-chips"></div>
                    <button type="button" id="item-link-unlink-btn">Unlink</button>
                    <p id="item-link-preview-area"></p>
                    <p id="item-link-preview-definition"></p>
                  </div>
                  <div id="item-link-reporting" class="hidden">
                    <div id="add_item_indicator_disaggregation_options_wrapper" class="hidden">
                      <div id="add_item_indicator_allowed_disaggregation_options_container"></div>
                    </div>
                    <div id="add_item_indicator_age_groups_config_wrapper" class="hidden">
                      <input type="text" name="age_groups_config" id="add_item_modal_indicator_age_groups_input">
                    </div>
                  </div>
                  <button type="button" class="item-link-modal-close">Done</button>
                </section>
              </div>
            </div>
            <div id="indirect-reach-row" style="display: none"><input type="checkbox" id="item-indirect-reach" disabled></div>
            <div id="disability-questions-row" style="display: none"><input type="checkbox" id="item-allow-disability-questions" disabled></div>
          </form>
        </div>
    `;
}

const modal = () => document.getElementById('item-modal');
const overlay = () => document.getElementById('item-indicator-link-modal');
const checkedOptions = () => Array.from(document.querySelectorAll(
    '#add_item_indicator_allowed_disaggregation_options_container input[type="checkbox"]:checked',
)).map((cb) => cb.value);
const hiddenOptions = () => Array.from(document.querySelectorAll(
    'input[type="hidden"][name="allowed_disaggregation_options"]',
)).map((n) => n.value);

function chooseBank(id) {
    const select = document.getElementById('item-link-bank-select');
    select.value = String(id);
    select.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('IndicatorLink reporting options', () => {
    beforeEach(() => {
        DataManager.data = { indicatorBankChoices: BANKS, disaggregationChoices: DISAGG_CHOICES };
        vi.spyOn(DataManager, 'getIndicatorById').mockImplementation(
            (id) => BANKS.find((b) => b.id === Number(id)) || null,
        );
        mountModalDom();
        IndicatorLink.reset(modal());
        IndicatorLink.sync(modal(), 'question', 'number');
    });

    afterEach(() => {
        vi.restoreAllMocks();
        document.body.innerHTML = '';
    });

    it('keeps the config overlay closed and shows a Link button for a data field', () => {
        expect(overlay().classList.contains('hidden')).toBe(true);
        expect(document.getElementById('item-link-open-btn').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('item-link-open-btn').querySelector('.item-link-open-label').textContent).toBe('Link indicator');
        expect(document.getElementById('item-link-reporting').classList.contains('hidden')).toBe(true);
        expect(document.getElementById('disability-questions-row').style.display).toBe('none');
    });

    it('opens the overlay from the Link button and closes it with Done', () => {
        document.getElementById('item-link-open-btn').click();
        expect(overlay().classList.contains('hidden')).toBe(false);
        document.querySelector('.item-link-modal-close').click();
        expect(overlay().classList.contains('hidden')).toBe(true);
    });

    it('ticks every disaggregation option when a People indicator is chosen', () => {
        chooseBank(10);

        expect(document.getElementById('item-link-reporting').classList.contains('hidden')).toBe(false);
        expect(checkedOptions()).toEqual(['total', 'sex', 'age', 'sex_age']);
        expect(hiddenOptions()).toEqual(['total', 'sex', 'age', 'sex_age']);
        expect(document.getElementById('add_item_indicator_age_groups_config_wrapper').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('item-link-open-btn').querySelector('.item-link-open-label').textContent).toBe('People reached');
    });

    it('binds the question label as read-only until the toggle is turned off', () => {
        const useName = document.querySelector('.item-link-use-name-btn');
        const useDef = document.querySelector('.item-link-use-definition-btn');
        const label = document.getElementById('item-question-label');
        const definition = document.getElementById('item-question-definition');
        expect(useName.classList.contains('hidden')).toBe(true);
        chooseBank(10);
        expect(useName.classList.contains('hidden')).toBe(false);
        expect(useDef.classList.contains('hidden')).toBe(false);

        useName.click();
        expect(useName.getAttribute('aria-pressed')).toBe('true');
        expect(useName.querySelector('.item-link-bind-label').textContent).toBe('Using indicator name');
        expect(document.getElementById('item-link-use-name').value).toBe('true');
        expect(label.value).toBe('People reached');
        expect(label.readOnly).toBe(true);
        expect(label.classList.contains('item-link-bound-field')).toBe(true);

        useName.click();
        expect(useName.getAttribute('aria-pressed')).toBe('false');
        expect(useName.querySelector('.item-link-bind-label').textContent).toBe('Use indicator name');
        expect(document.getElementById('item-link-use-name').value).toBe('false');
        expect(label.readOnly).toBe(false);
        expect(label.classList.contains('item-link-bound-field')).toBe(false);
        expect(label.value).toBe('People reached');

        useDef.click();
        expect(useDef.getAttribute('aria-pressed')).toBe('true');
        expect(document.getElementById('item-link-use-definition').value).toBe('true');
        expect(definition.value).toBe('People NS programmes reached.');
        expect(definition.readOnly).toBe(true);
    });

    it('shows disaggregation but no age groups for a Staff indicator', () => {
        chooseBank(20);

        expect(document.getElementById('add_item_indicator_disaggregation_options_wrapper').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('add_item_indicator_age_groups_config_wrapper').classList.contains('hidden')).toBe(true);
    });

    it('hides disaggregation for an indicator whose unit cannot be disaggregated', () => {
        chooseBank(30);

        expect(document.getElementById('item-link-reporting').classList.contains('hidden')).toBe(false);
        expect(document.getElementById('add_item_indicator_disaggregation_options_wrapper').classList.contains('hidden')).toBe(true);
        expect(hiddenOptions()).toEqual([]);
    });

    it('ticks every option again when the linked indicator changes', () => {
        chooseBank(10);
        document.getElementById('disagg-sex').checked = false;
        document.getElementById('disagg-age').checked = false;

        chooseBank(20);

        expect(checkedOptions()).toEqual(['total', 'sex', 'age', 'sex_age']);
    });

    it('keeps the ticks when the same indicator is re-rendered', () => {
        chooseBank(10);
        const sex = document.getElementById('disagg-sex');
        sex.checked = false;
        sex.dispatchEvent(new Event('change', { bubbles: true }));
        document.getElementById('disagg-age').checked = false;

        IndicatorLink.sync(modal(), 'question', 'number');

        expect(checkedOptions()).toEqual(['total', 'sex_age']);
    });

    it('enables indirect reach and disability questions only for a linked People/Staff/Volunteers number', () => {
        chooseBank(10);
        expect(document.getElementById('indirect-reach-row').style.display).toBe('');
        expect(document.getElementById('item-indirect-reach').disabled).toBe(false);
        expect(document.getElementById('disability-questions-row').style.display).toBe('');

        chooseBank(30);
        expect(document.getElementById('indirect-reach-row').style.display).toBe('none');
        expect(document.getElementById('item-indirect-reach').disabled).toBe(true);
        expect(document.getElementById('disability-questions-row').style.display).toBe('');
    });

    it('restores saved options and age groups when editing', () => {
        IndicatorLink.populate(modal(), {
            indicator_bank_id: 10,
            question_type: 'number',
            allowed_disaggregation_options: ['total', 'age'],
            age_groups_config: '0-4,5+',
        });

        expect(document.getElementById('item-link-bank-select').value).toBe('10');
        expect(checkedOptions()).toEqual(['total', 'age']);
        expect(hiddenOptions()).toEqual(['total', 'age']);
        expect(document.getElementById('add_item_modal_indicator_age_groups_input').value).toBe('0-4,5+');
        expect(document.querySelector('.item-link-use-name-btn').classList.contains('hidden')).toBe(false);
    });

    it('restores a saved name binding as a pressed, read-only field', () => {
        document.getElementById('item-question-label').value = 'People reached';
        IndicatorLink.populate(modal(), {
            indicator_bank_id: 10,
            question_type: 'number',
            label: 'People reached',
            config: { use_indicator_name: true },
        });

        const useName = document.querySelector('.item-link-use-name-btn');
        const label = document.getElementById('item-question-label');
        expect(useName.getAttribute('aria-pressed')).toBe('true');
        expect(document.getElementById('item-link-use-name').value).toBe('true');
        expect(label.value).toBe('People reached');
        expect(label.readOnly).toBe(true);
    });

    it('guesses a name binding for a legacy row whose label is the bank name and has no translations', () => {
        document.getElementById('item-question-label').value = 'People reached';
        IndicatorLink.populate(modal(), {
            indicator_bank_id: 10,
            question_type: 'number',
            label: 'People reached',
            label_translations: {},
            config: {},
        });

        expect(document.querySelector('.item-link-use-name-btn').getAttribute('aria-pressed')).toBe('true');
        expect(document.getElementById('item-link-use-name').value).toBe('true');
    });

    it('does not guess a binding when the item has its own translations (saving would drop them)', () => {
        document.getElementById('item-question-label').value = 'People reached';
        document.getElementById('item-question-definition').value = 'People NS programmes reached.';
        IndicatorLink.populate(modal(), {
            indicator_bank_id: 10,
            question_type: 'number',
            label: 'People reached',
            label_translations: { fr: 'Personnes atteintes' },
            definition: 'People NS programmes reached.',
            definition_translations: { fr: 'Personnes touchées par les programmes.' },
            config: {},
        });

        expect(document.querySelector('.item-link-use-name-btn').getAttribute('aria-pressed')).toBe('false');
        expect(document.querySelector('.item-link-use-definition-btn').getAttribute('aria-pressed')).toBe('false');
        expect(document.getElementById('item-link-use-name').value).toBe('false');
        expect(document.getElementById('item-link-use-definition').value).toBe('false');
        expect(document.getElementById('item-question-label').readOnly).toBe(false);
    });

    it('clears reporting values and hides the options when unlinked', () => {
        chooseBank(10);
        document.getElementById('item-indirect-reach').checked = true;

        document.getElementById('item-link-unlink-btn').click();

        expect(document.getElementById('item-link-bank-select').value).toBe('');
        expect(document.getElementById('item-link-reporting').classList.contains('hidden')).toBe(true);
        expect(document.getElementById('item-indirect-reach').checked).toBe(false);
        expect(hiddenOptions()).toEqual([]);
        expect(document.querySelector('.item-link-use-name-btn').classList.contains('hidden')).toBe(true);
    });

    describe('widget switch notice for a saved item', () => {
        const notice = () => document.getElementById('item-link-switch-notice');
        const noticeText = () => document.querySelector('[data-link-switch-text]').textContent;

        it('stays hidden while a saved linked field keeps its link', () => {
            IndicatorLink.populate(modal(), { indicator_bank_id: 10, question_type: 'number' });

            expect(notice().classList.contains('hidden')).toBe(true);
        });

        it('warns that a breakdown is replaced by the total when a saved linked field is unlinked', () => {
            IndicatorLink.populate(modal(), { indicator_bank_id: 10, question_type: 'number' });

            document.getElementById('item-link-unlink-btn').click();

            expect(notice().classList.contains('hidden')).toBe(false);
            expect(noticeText()).toMatch(/single value/);
            expect(noticeText()).toMatch(/breakdown/);
        });

        it('explains that saved answers show as totals when a saved plain field gets linked', () => {
            IndicatorLink.populate(modal(), { question_type: 'number' });

            chooseBank(10);

            expect(notice().classList.contains('hidden')).toBe(false);
            expect(noticeText()).toMatch(/indicator widget/);
            expect(noticeText()).toMatch(/totals/);
        });

        it('says nothing while creating a new item', () => {
            chooseBank(10);

            expect(notice().classList.contains('hidden')).toBe(true);
        });

        it('says nothing for a choice field because linking does not switch its widget', () => {
            IndicatorLink.sync(modal(), 'question', 'single_choice');
            IndicatorLink.populate(modal(), { indicator_bank_id: 10, question_type: 'single_choice' });

            document.getElementById('item-link-unlink-btn').click();

            expect(document.getElementById('item-link-bank-select').value).toBe('');
            expect(notice().classList.contains('hidden')).toBe(true);
        });
    });

    it('offers no reporting options for a choice field even when linked', () => {
        IndicatorLink.sync(modal(), 'question', 'single_choice');
        IndicatorLink.populate(modal(), { indicator_bank_id: 10, question_type: 'single_choice' });

        expect(document.getElementById('item-link-reporting').classList.contains('hidden')).toBe(true);
    });
});
