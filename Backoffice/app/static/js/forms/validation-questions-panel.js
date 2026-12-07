/**
 * Entry form — validation questions panel (answer + field highlight).
 */
(function () {
    const banner = document.getElementById('validation-questions-banner');
    if (!banner) return;

    const list = document.getElementById('validation-questions-list');
    const toggle = document.getElementById('validation-questions-toggle');

    function labelFor(key, fallback) {
        return banner.dataset[key] || fallback;
    }

    function showError(message) {
        if (typeof window.showAlert === 'function') {
            window.showAlert(message, 'error');
        } else if (typeof console !== 'undefined') {
            console.warn(message);
        }
    }

    function setLoading(btn, loading) {
        if (loading) {
            btn.dataset.originalHtml = btn.innerHTML;
            btn.disabled = true;
            btn.setAttribute('aria-busy', 'true');
            btn.innerHTML = '';
            const spinner = document.createElement('i');
            spinner.className = 'fas fa-spinner fa-spin mr-2';
            spinner.setAttribute('aria-hidden', 'true');
            btn.appendChild(spinner);
            btn.appendChild(document.createTextNode(labelFor('msgSubmitting', window.t('Submitting…'))));
        } else {
            btn.disabled = false;
            btn.removeAttribute('aria-busy');
            if (btn.dataset.originalHtml !== undefined) {
                btn.innerHTML = btn.dataset.originalHtml;
                delete btn.dataset.originalHtml;
            }
        }
    }

    if (toggle && list) {
        // Keep the disclosure state machine-readable for assistive tech.
        toggle.setAttribute('aria-controls', 'validation-questions-list');
        toggle.setAttribute('aria-expanded', list.classList.contains('hidden') ? 'false' : 'true');
        toggle.addEventListener('click', () => {
            list.classList.toggle('hidden');
            toggle.setAttribute('aria-expanded', list.classList.contains('hidden') ? 'false' : 'true');
        });
    }

    banner.querySelectorAll('.validation-answer-submit').forEach((btn) => {
        btn.addEventListener('click', async () => {
            if (btn.disabled) return;
            const card = btn.closest('.validation-question-card');
            const qid = btn.dataset.questionId;
            const input = card?.querySelector('.validation-answer-input');
            const answer = (input?.value || '').trim();
            if (!answer) return;
            setLoading(btn, true);
            try {
                // apiFetch adds the CSRF header, parses JSON and throws on non-2xx responses.
                const apiFetch = window.apiFetch || window.fetchJson;
                if (typeof apiFetch !== 'function') {
                    throw new Error(labelFor('msgError', window.t('Could not submit your answer. Please try again.')));
                }
                await apiFetch(`/api/v1/validation-questions/${encodeURIComponent(qid)}/answer`, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        Accept: 'application/json',
                    },
                    body: JSON.stringify({ answer_text: answer }),
                });
                if (card) card.remove();
            } catch (err) {
                setLoading(btn, false);
                showError((err && err.message) || labelFor('msgError', window.t('Could not submit your answer. Please try again.')));
            }
        });
    });

    document.querySelectorAll('.validation-question-card[data-form-item-id]').forEach((card) => {
        const itemId = card.dataset.formItemId;
        const field = document.querySelector(`[data-item-id="${itemId}"], #form-item-${itemId}`);
        if (field) {
            field.classList.add('ring-2', 'ring-amber-400', 'rounded');
        }
    });

    const params = new URLSearchParams(window.location.search);
    const highlight = params.get('highlight_validation');
    if (highlight) {
        const card = banner.querySelector(`[data-question-id="${highlight}"]`);
        card?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
})();
