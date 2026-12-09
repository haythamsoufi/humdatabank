/* Draft or regenerate a monitoring plan from the operational strategy.
   The request only queues a background job. This script polls its stages. */
(function () {
    'use strict';

    var form = document.querySelector('[data-dref-strategy-form]');
    var panel = document.querySelector('[data-dref-strategy-panel]');
    if (!form || !panel) {
        return;
    }

    var statusTemplate = form.getAttribute('data-status-url') || '';
    var startFailed = form.getAttribute('data-msg-start-failed') || '';
    var statusFailed = form.getAttribute('data-msg-status-failed') || '';
    var messageEl = panel.querySelector('[data-strategy-message]');
    var bar = panel.querySelector('[data-strategy-bar]');
    var meter = panel.querySelector('[data-strategy-meter]');
    var countEl = panel.querySelector('[data-strategy-count]');
    var button = form.querySelector('button[type="submit"]');
    var http = window.csrfFetch || window.fetch;
    var jobId = '';
    var percentSeen = 0;
    var timer = null;
    var misses = 0;

    function jobUrl(id) {
        return statusTemplate.replace('__JOB__', encodeURIComponent(id));
    }

    function terminal(status) {
        return status === 'completed' || status === 'failed' || status === 'cancelled';
    }

    function render(payload) {
        if (!payload) {
            return;
        }
        panel.classList.remove('hidden');
        var pct = Number(payload.percent || 0);
        if (pct < percentSeen && !terminal(payload.status)) {
            pct = percentSeen;
        }
        percentSeen = pct;
        var failed = payload.status === 'failed';
        var text = failed && payload.error ? payload.error : (payload.message || '');
        if (messageEl) {
            messageEl.textContent = text;
        }
        if (bar) {
            bar.style.width = Math.max(0, Math.min(100, pct)) + '%';
        }
        if (meter) {
            meter.setAttribute('aria-valuenow', String(Math.round(pct)));
            meter.setAttribute('aria-valuetext', text);
        }
        if (countEl) {
            countEl.textContent = Math.round(pct) + '%';
        }
        if (button) {
            button.disabled = !terminal(payload.status);
        }
    }

    function stop() {
        if (timer) {
            window.clearTimeout(timer);
            timer = null;
        }
    }

    function finish(payload) {
        stop();
        render(payload);
        if (payload.status === 'completed' && payload.redirect_url) {
            window.setTimeout(function () {
                window.location.assign(payload.redirect_url);
            }, 700);
        }
    }

    function poll() {
        if (!jobId) {
            return;
        }
        http(jobUrl(jobId), { headers: { Accept: 'application/json' } })
            .then(function (response) {
                if (!response.ok) {
                    throw new Error('status');
                }
                return response.json();
            })
            .then(function (payload) {
                misses = 0;
                if (terminal(payload.status)) {
                    finish(payload);
                    return;
                }
                render(payload);
                timer = window.setTimeout(poll, 1500);
            })
            .catch(function () {
                misses += 1;
                if (misses >= 4) {
                    stop();
                    panel.classList.remove('hidden');
                    if (messageEl) {
                        messageEl.textContent = statusFailed;
                    }
                    if (button) {
                        button.disabled = false;
                    }
                    return;
                }
                timer = window.setTimeout(poll, 2000);
            });
    }

    function follow(payload) {
        jobId = String(payload.job_id || '');
        render(payload);
        stop();
        if (terminal(payload.status)) {
            finish(payload);
        } else {
            timer = window.setTimeout(poll, 400);
        }
    }

    form.addEventListener('submit', function (event) {
        event.preventDefault();
        if (button) {
            button.disabled = true;
        }
        percentSeen = 0;
        misses = 0;
        panel.classList.remove('hidden');
        http(form.getAttribute('action') || window.location.href, {
            method: 'POST',
            body: new FormData(form),
            headers: { Accept: 'application/json' }
        })
            .then(function (response) {
                return response.json().then(
                    function (body) {
                        return { ok: response.ok, body: body || {} };
                    },
                    function () {
                        return { ok: false, body: {} };
                    }
                );
            })
            .then(function (result) {
                if (!result.ok || !result.body.job_id) {
                    panel.classList.remove('hidden');
                    if (messageEl) {
                        messageEl.textContent = result.body.error || startFailed;
                    }
                    if (button) {
                        button.disabled = false;
                    }
                    return;
                }
                follow(result.body);
            })
            .catch(function () {
                if (messageEl) {
                    messageEl.textContent = startFailed;
                }
                if (button) {
                    button.disabled = false;
                }
            });
    });

    var resumed = panel.getAttribute('data-active-job');
    if (resumed) {
        try {
            follow(JSON.parse(resumed));
        } catch (error) {
            if (button) {
                button.disabled = false;
            }
        }
    }
})();
