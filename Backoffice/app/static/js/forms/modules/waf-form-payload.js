// Build a WAF-safe outbound payload without writing `b64:` into visible fields.
//
// AJAX save and the final Submit POST both send FormData. Encoding and
// chunking happen on that copy so Comments, matrix JSON, plugin payloads,
// and other narrative answers stay readable if validation blocks submit
// or the save round-trip is still open.

import {
    encodeWafSensitiveFormData,
    pruneEmptyWafRiskFields,
} from './question-text-waf-encode.js';
import { chunkLargeFormDataValues } from './matrix-field-chunking.js';

const _t = (k) => (typeof window.t === 'function' ? window.t(k) : k);

export function protectFormDataForWaf(formEl, formData) {
    encodeWafSensitiveFormData(formEl, formData);
    chunkLargeFormDataValues(formEl, formData);
    return formData;
}

function formDataFromSubmitEvent(form, event) {
    const submitter = event && event.submitter;
    try {
        return submitter ? new FormData(form, submitter) : new FormData(form);
    } catch (_) {
        const formData = new FormData(form);
        if (submitter && submitter.name) {
            formData.set(submitter.name, submitter.value);
        }
        return formData;
    }
}

function navigateAfterSubmit(url) {
    if (!url) return;
    try {
        window.location.assign(url);
    } catch (_) {
        window.location.href = url;
    }
}

function resetSubmitGuard(form) {
    try {
        if (window.FormSubmitGuard && typeof window.FormSubmitGuard.reset === 'function') {
            window.FormSubmitGuard.reset(form);
        }
    } catch (_) { /* no-op */ }
}

let _nativeSubmitPayloadInstalled = false;

/**
 * Intercept a validated native Submit on the entry form, POST a WAF-safe
 * FormData copy, then follow the same redirect a browser POST would have.
 * Visible fields are never rewritten.
 */
export function installNativeSubmitWafPayload() {
    if (_nativeSubmitPayloadInstalled || typeof document === 'undefined') return;
    _nativeSubmitPayloadInstalled = true;

    document.addEventListener('submit', (event) => {
        const form = event.target;
        if (!form || form.id !== 'focalDataEntryForm') return;
        if (event.defaultPrevented) return;

        event.preventDefault();

        const formData = formDataFromSubmitEvent(form, event);
        protectFormDataForWaf(form, formData);
        pruneEmptyWafRiskFields(formData);

        const actionAttr = form.getAttribute('action') || window.location.href;
        const fetchFn = (window.getFetch && window.getFetch()) || fetch;

        Promise.resolve(fetchFn(actionAttr, {
            method: (form.getAttribute('method') || 'POST').toUpperCase(),
            body: formData,
            credentials: 'same-origin',
        })).then((response) => {
            navigateAfterSubmit((response && response.url) || actionAttr);
        }).catch(() => {
            resetSubmitGuard(form);
            if (typeof window.showFlashMessage === 'function') {
                window.showFlashMessage(
                    _t('Request was rejected. Refresh the page and try again.'),
                    'danger',
                );
            }
        });
    });
}
