// Encode resource title/description fields on the outbound POST only.
// Visible inputs stay as typed text if the request fails or the page stays open.
// Wire format matches the previous in-place encoder: raw base64, no `b64:` prefix.
// Server: _decode_b64_form_text_fields() in content_management.py.

(function () {
    'use strict';

    const SKIP = { csrf_token: 1, document_year: 1 };

    function toB64(str) {
        try {
            return btoa(unescape(encodeURIComponent(str)));
        } catch (_) {
            return str;
        }
    }

    function shouldEncode(el) {
        if (!el || !el.name || !el.value) return false;
        if (SKIP[el.name]) return false;
        if (el.name.indexOf('external_url_') === 0) return false;
        return true;
    }

    function encodeResourceFormData(form, formData) {
        form.querySelectorAll('input[type="text"], textarea').forEach((el) => {
            if (!shouldEncode(el) || !formData.has(el.name)) return;
            const values = formData.getAll(el.name);
            if (values.length !== 1 || typeof values[0] !== 'string') return;
            formData.set(el.name, toB64(values[0]));
        });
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

    function install() {
        const form = document.querySelector('form[enctype="multipart/form-data"]');
        if (!form || form.dataset.resourceWafBound === '1') return;
        form.dataset.resourceWafBound = '1';

        form.addEventListener('submit', (event) => {
            if (event.defaultPrevented) return;
            event.preventDefault();

            const formData = encodeResourceFormData(form, formDataFromSubmitEvent(form, event));
            const actionAttr = form.getAttribute('action') || window.location.href;
            const fetchFn = (window.getFetch && window.getFetch()) || fetch;

            Promise.resolve(fetchFn(actionAttr, {
                method: (form.getAttribute('method') || 'POST').toUpperCase(),
                body: formData,
                credentials: 'same-origin',
            })).then((response) => {
                const nextUrl = (response && response.url) || actionAttr;
                window.location.assign(nextUrl);
            }).catch(() => {
                if (typeof window.showAlert === 'function') {
                    window.showAlert('Request was rejected. Refresh the page and try again.', 'error');
                }
            });
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', install);
    } else {
        install();
    }

    window.encodeResourceFormData = encodeResourceFormData;
}());
