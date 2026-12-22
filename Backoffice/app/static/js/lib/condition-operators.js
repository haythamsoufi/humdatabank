/**
 * Condition operators shared by the form builder (labels) and the entry form
 * (evaluation). The builder offers a catalog per field type. Evaluation also
 * accepts the legacy aliases ``equals`` / ``not_equals``.
 *
 * Text operators that only appear in the builder catalog (starts with, ends
 * with) are listed for the picker. Evaluation of those ids stays with the
 * entry-form caller until a product rule defines them. ``contains`` and
 * ``not_contains`` are evaluated here: a multiple-choice answer contains an
 * option when that option is selected, and a text answer contains a substring.
 */

export const conditionTypesMap = {
    'Number': [
        {value: 'equal_to', label: window.t('Equal to')},
        {value: 'not_equal_to', label: window.t('Not equal to')},
        {value: 'greater_than', label: 'Greater than (>)'},
        {value: 'greater_than_or_equal_to', label: 'Greater than or equal to (>=)'},
        {value: 'less_than', label: 'Less than (<)'},
        {value: 'less_than_or_equal_to', label: 'Less than or equal to (<=)'},
        {value: 'is_empty', label: window.t('Is empty')},
        {value: 'is_not_empty', label: window.t('Is not empty')}
    ],
    'text': [
        {value: 'equal_to', label: window.t('Equal to')},
        {value: 'not_equal_to', label: window.t('Not equal to')},
        {value: 'in', label: window.t('Is in')},
        {value: 'not_in', label: window.t('Is not in')},
        {value: 'contains', label: 'Contains'},
        {value: 'not_contains', label: window.t('Does not contain')},
        {value: 'starts_with', label: window.t('Starts with')},
        {value: 'ends_with', label: window.t('Ends with')},
        {value: 'is_empty', label: window.t('Is empty')},
        {value: 'is_not_empty', label: window.t('Is not empty')}
    ],
    'textarea': [
        {value: 'equal_to', label: window.t('Equal to')},
        {value: 'not_equal_to', label: window.t('Not equal to')},
        {value: 'contains', label: 'Contains'},
        {value: 'not_contains', label: window.t('Does not contain')},
        {value: 'is_empty', label: window.t('Is empty')},
        {value: 'is_not_empty', label: window.t('Is not empty')}
    ],
    'yesno': [
        {value: 'is_yes', label: window.t('Is Yes')},
        {value: 'is_no', label: window.t('Is No')},
        {value: 'is_empty', label: window.t('Is empty (no answer)')},
        {value: 'is_not_empty', label: window.t('Is answered')}
    ],
    'single_choice': [
        {value: 'equal_to', label: 'Is'},
        {value: 'not_equal_to', label: window.t('Is not')},
        {value: 'is_empty', label: window.t('Is empty')},
        {value: 'is_not_empty', label: window.t('Is not empty')}
    ],
    'multiple_choice': [
        {value: 'contains', label: 'Contains'},
        {value: 'not_contains', label: window.t('Does not contain')},
        {value: 'is_empty', label: window.t('Is empty')},
        {value: 'is_not_empty', label: window.t('Is not empty')}
    ],
    'date': [
        {value: 'equal_to', label: 'Is'},
        {value: 'not_equal_to', label: window.t('Is not')},
        {value: 'greater_than', label: window.t('Is after')},
        {value: 'greater_than_or_equal_to', label: window.t('Is on or after')},
        {value: 'less_than', label: window.t('Is before')},
        {value: 'less_than_or_equal_to', label: window.t('Is on or before')},
        {value: 'is_empty', label: window.t('Is empty')},
        {value: 'is_not_empty', label: window.t('Is not empty')}
    ],
    'datetime': [
        {value: 'equal_to', label: 'Is'},
        {value: 'not_equal_to', label: window.t('Is not')},
        {value: 'greater_than', label: window.t('Is after')},
        {value: 'greater_than_or_equal_to', label: window.t('Is on or after')},
        {value: 'less_than', label: window.t('Is before')},
        {value: 'less_than_or_equal_to', label: window.t('Is on or before')},
        {value: 'is_empty', label: window.t('Is empty')},
        {value: 'is_not_empty', label: window.t('Is not empty')}
    ],
    'document': [
        {value: 'is_empty', label: window.t('Is empty (No document uploaded)')},
        {value: 'is_not_empty', label: window.t('Is not empty (Document uploaded)')}
    ]
};

function comparableConditionValue(value) {
    if (value === null || value === undefined) return '';
    return String(value).trim();
}

function membershipValues(value) {
    const raw = Array.isArray(value) ? value : String(value ?? '').split(',');
    const seen = [];
    raw.forEach((item) => {
        const text = comparableConditionValue(item);
        if (text && !seen.includes(text)) seen.push(text);
    });
    return seen;
}

function parseComparableNumber(value) {
    if (value === null || value === undefined) return NaN;
    if (typeof value === 'number') return value;
    const str = String(value).trim();
    if (str === '') return NaN;
    const unformatted = typeof window.__numericUnformat === 'function'
        ? window.__numericUnformat(str)
        : str.replace(/,/g, '').replace(/'/g, '');
    return parseFloat(unformatted);
}

function valueContains(actualValue, expectedValue) {
    const expected = comparableConditionValue(expectedValue).toLowerCase();
    if (!expected) return false;
    const parts = Array.isArray(actualValue)
        ? actualValue
        : String(actualValue ?? '').split(',');
    const tokens = parts.map((item) => comparableConditionValue(item).toLowerCase()).filter(Boolean);
    if (tokens.some((token) => token === expected)) return true;
    if (Array.isArray(actualValue)) return false;
    return comparableConditionValue(actualValue).toLowerCase().includes(expected);
}

function isValueEmpty(value) {
    if (value === null || value === undefined) {
        return true;
    }
    if (typeof value === 'string') {
        return value.trim() === '';
    }
    if (typeof value === 'number') {
        return false;
    }
    if (Array.isArray(value)) {
        return value.length === 0;
    }
    if (typeof value === 'object') {
        return Object.keys(value).length === 0;
    }
    return false;
}

/**
 * Evaluate one condition. Returns ``undefined`` when ``conditionType`` is not
 * an operator the entry form implements (the caller treats that as not met).
 */
export function compareCondition(conditionType, actualValue, expectedValue) {
    switch (conditionType) {
        case 'is_empty':
            return isValueEmpty(actualValue);
        case 'is_not_empty':
            return !isValueEmpty(actualValue);
        case 'equals':
        case 'equal_to':
            return comparableConditionValue(actualValue) === comparableConditionValue(expectedValue);
        case 'not_equals':
        case 'not_equal_to':
            return comparableConditionValue(actualValue) !== comparableConditionValue(expectedValue);
        case 'in':
            return membershipValues(expectedValue).includes(comparableConditionValue(actualValue));
        case 'not_in':
            return !membershipValues(expectedValue).includes(comparableConditionValue(actualValue));
        case 'is_yes':
            return actualValue !== null && actualValue !== undefined && String(actualValue).toLowerCase().trim() === 'yes';
        case 'is_no':
            return actualValue !== null && actualValue !== undefined && String(actualValue).toLowerCase().trim() === 'no';
        case 'greater_than': {
            const actualNum = parseComparableNumber(actualValue);
            const expectedNum = parseComparableNumber(expectedValue);
            return !isNaN(actualNum) && !isNaN(expectedNum) && actualNum > expectedNum;
        }
        case 'less_than': {
            const actualNum = parseComparableNumber(actualValue);
            const expectedNum = parseComparableNumber(expectedValue);
            return !isNaN(actualNum) && !isNaN(expectedNum) && actualNum < expectedNum;
        }
        case 'greater_than_or_equal_to': {
            const actualNum = parseComparableNumber(actualValue);
            const expectedNum = parseComparableNumber(expectedValue);
            return !isNaN(actualNum) && !isNaN(expectedNum) && actualNum >= expectedNum;
        }
        case 'less_than_or_equal_to': {
            const actualNum = parseComparableNumber(actualValue);
            const expectedNum = parseComparableNumber(expectedValue);
            return !isNaN(actualNum) && !isNaN(expectedNum) && actualNum <= expectedNum;
        }
        case 'contains':
            return valueContains(actualValue, expectedValue);
        case 'not_contains':
            return !valueContains(actualValue, expectedValue);
        default:
            return undefined;
    }
}
