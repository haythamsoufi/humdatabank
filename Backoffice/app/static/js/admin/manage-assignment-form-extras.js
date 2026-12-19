/* Template data-owner prefill, template+period duplicate warning and submission-review recipient picker */
/* for the assignment form. Moved verbatim from manage-assignment.js (FE-22). Classic script: load right after */
/* manage-assignment.js; it reads the same window.manageAssignmentConfig. */
(function () {
    'use strict';
    var cfg = window.manageAssignmentConfig || {};
    // CSRF-aware fetch (core/csrf.js getFetch) so every request refreshes expired tokens and shares one error path.
    function hdFetch(url, options) {
        var impl = (typeof window.getFetch === 'function' && window.getFetch()) || window.fetch.bind(window);
        return impl(url, options);
    }

// --- Template Data Owner Prefill ---
(function () {
    // Pre-fill data owner from template's owned_by when template selection changes
    const templateSelect = document.querySelector('select[name="template_id"]');
    const dataOwnerSelect = document.getElementById('data_owner_id_select');
    const exportExcelCheckbox = document.getElementById('enable_export_excel');
    const importExcelCheckbox = document.getElementById('enable_import_excel');
    const exportPdfCheckbox = document.getElementById('enable_export_pdf');
    if (!templateSelect || !(cfg.urls && cfg.urls.templateOwnedByBase)) return;

    let exportExcelUserTouched = exportExcelCheckbox ? exportExcelCheckbox.checked : false;
    let importExcelUserTouched = importExcelCheckbox ? importExcelCheckbox.checked : false;
    let exportPdfUserTouched = exportPdfCheckbox ? exportPdfCheckbox.checked : false;
    if (exportExcelCheckbox) {
        exportExcelCheckbox.addEventListener('change', function () {
            exportExcelUserTouched = true;
        });
    }
    if (importExcelCheckbox) {
        importExcelCheckbox.addEventListener('change', function () {
            importExcelUserTouched = true;
        });
    }
    if (exportPdfCheckbox) {
        exportPdfCheckbox.addEventListener('change', function () {
            exportPdfUserTouched = true;
        });
    }

    function syncGenericExcelDefaults(templateMeta) {
        if (cfg.isNew !== true && cfg.isNew !== 'true') {
            return;
        }
        if (exportPdfCheckbox && !exportPdfUserTouched) {
            exportPdfCheckbox.checked = Boolean(templateMeta && templateMeta.enable_export_pdf);
        }
        if (exportExcelCheckbox && !exportExcelUserTouched) {
            exportExcelCheckbox.checked = Boolean(templateMeta && templateMeta.enable_export_excel);
        }
        if (importExcelCheckbox && !importExcelUserTouched) {
            importExcelCheckbox.checked = Boolean(templateMeta && templateMeta.enable_import_excel);
        }
    }

    const TEMPLATES_API = cfg.urls.adminBase;

    async function prefillDataOwnerFromTemplate(templateId) {
        // Runs even without a data-owner field on this form: the fetched template
        // metadata also drives syncGenericExcelDefaults (Export/Import Excel, PDF).
        if (!templateId) return;
        try {
            const resp = await hdFetch(cfg.urls.templateOwnedByBase + '/' + templateId + '/owned-by', {
                headers: { 'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest' }
            });
            if (!resp.ok) return;
            const data = await resp.json();
            syncGenericExcelDefaults(data);
            if (dataOwnerSelect && data && data.owned_by_user_id) {
                // Only pre-fill if data owner is not already set
                if (!dataOwnerSelect.value || dataOwnerSelect.value === '') {
                    dataOwnerSelect.value = data.owned_by_user_id;
                }
            }
        } catch (e) {
            // Non-critical: silently ignore if API fails
        }
    }

    // On template change (new assignment form). Absent on the project settings page.
    if (templateSelect) {
        templateSelect.addEventListener('change', function () {
            prefillDataOwnerFromTemplate(this.value);
        });
        if (!cfg.assignmentId && templateSelect.value) {
            prefillDataOwnerFromTemplate(templateSelect.value);
        }
    }
})();

// Live warning when the chosen template + period already has an assignment.
(function initTemplatePeriodDuplicateWarning() {
    var warningEl = document.getElementById('template-period-duplicate-warning');
    var templateSelect = document.querySelector('select[name="template_id"]');
    var periodField = document.querySelector('input[name="period_name"]');
    if (!warningEl || !templateSelect || !periodField || !(cfg.urls && cfg.urls.checkDuplicate)) return;

    var messageEl = warningEl.querySelector('[data-role="message"]');
    var timer = null;
    var requestSeq = 0;
    var lastKey = null;

    var blocked = false;
    var blockedTitle = '';

    // The Create/Update button lives in the page header (linked to the form via `form=`).
    function submitButtons() {
        var btn = document.getElementById('manageAssignmentSubmitBtn');
        return btn ? [btn] : [];
    }

    function setBlocked(isBlocked) {
        blocked = isBlocked;
        submitButtons().forEach(function (btn) {
            btn.disabled = isBlocked;
            btn.setAttribute('aria-disabled', isBlocked ? 'true' : 'false');
            btn.classList.toggle('opacity-50', isBlocked);
            btn.classList.toggle('cursor-not-allowed', isBlocked);
            if (isBlocked) {
                if (btn.dataset.dupOrigTitle === undefined) btn.dataset.dupOrigTitle = btn.getAttribute('title') || '';
                btn.setAttribute('title', blockedTitle);
            } else if (btn.dataset.dupOrigTitle !== undefined) {
                if (btn.dataset.dupOrigTitle) btn.setAttribute('title', btn.dataset.dupOrigTitle);
                else btn.removeAttribute('title');
                delete btn.dataset.dupOrigTitle;
            }
        });
    }

    // Enter-key submits bypass the disabled button; stop them before other handlers run.
    document.addEventListener('submit', function (e) {
        if (!blocked || e.target !== document.getElementById('manageAssignmentForm')) return;
        e.preventDefault();
        e.stopImmediatePropagation();
        warningEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }, true);

    function hideWarning() {
        warningEl.classList.add('hidden');
        setBlocked(false);
    }

    function showWarning(assignment) {
        var scheduled = !!(assignment && assignment.scheduled);
        var tpl = scheduled
            ? (cfg.t.scheduledPeriodTaken || cfg.t.duplicateScheduledAssignment || '')
            : (assignment && assignment.id != null
                ? (cfg.t.templatePeriodTaken || '').replace('{id}', assignment.id)
                : (cfg.t.templatePeriodTakenRestricted || ''));
        if (messageEl) messageEl.textContent = tpl;
        warningEl.classList.remove('hidden');
        blockedTitle = tpl;
        setBlocked(true);
    }

    async function runCheck() {
        var templateId = parseInt(templateSelect.value, 10);
        var periodName = (periodField.value || '').trim();
        if (!templateId || !periodName) {
            lastKey = null;
            hideWarning();
            return;
        }
        var key = templateId + '|' + periodName;
        if (key === lastKey) return;
        lastKey = key;
        var seq = ++requestSeq;
        var url = cfg.urls.checkDuplicate +
            '?template_id=' + encodeURIComponent(templateId) +
            '&period_name=' + encodeURIComponent(periodName);
        if (cfg.assignmentId) {
            url += '&exclude_assignment_id=' + encodeURIComponent(cfg.assignmentId);
        }
        if (cfg.scheduledCreateId) {
            url += '&exclude_schedule_id=' + encodeURIComponent(cfg.scheduledCreateId);
        }
        try {
            var resp = await hdFetch(url, {
                headers: { 'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest' }
            });
            if (!resp.ok) { hideWarning(); return; }
            var data = await resp.json();
            if (seq !== requestSeq) return; // a newer selection superseded this response
            if (data && data.success && data.exists) {
                showWarning(data.assignment || {});
            } else {
                hideWarning();
            }
        } catch (e) {
            // Non-critical: the server still guards on submit.
            lastKey = null;
        }
    }

    function scheduleCheck() {
        // Defer so the period generator has refreshed the hidden period_name field.
        clearTimeout(timer);
        timer = setTimeout(runCheck, 300);
    }

    templateSelect.addEventListener('change', scheduleCheck);
    // Capture phase: year pickers may dispatch non-bubbling events.
    ['input', 'change'].forEach(function (evt) {
        document.addEventListener(evt, function (e) {
            var t = e.target;
            if (t && t.closest && t.closest('#period-type, .period-fields')) scheduleCheck();
        }, true);
    });
    scheduleCheck();
})();

(function initSubmissionReviewRecipientPicker() {
    var reviewCfg = cfg.submissionReviewRecipient || {};
    var searchInput = document.getElementById('submission-review-user-search');
    var resultsBox = document.getElementById('submission-review-user-results');
    var selectedWrap = document.getElementById('submission-review-selected-users');
    var hiddenInput = document.getElementById('submission_review_recipient_user_ids');
    var picker = document.getElementById('submission-review-user-picker');
    if (!searchInput || !resultsBox || !selectedWrap || !hiddenInput || !picker) {
        return;
    }

    var searchUrl = (cfg.urls && cfg.urls.reviewRecipientSearch) || '';
    var modeRadios = document.querySelectorAll('input[name="submission_review_recipient_mode"]');
    var searchTimer = null;
    var selectedUsers = Array.isArray(reviewCfg.users) ? reviewCfg.users.slice() : [];

    function currentMode() {
        var checked = document.querySelector('input[name="submission_review_recipient_mode"]:checked');
        return checked ? checked.value : 'fds_member';
    }

    function togglePickerVisibility() {
        var show = currentMode() === 'specific_admin';
        picker.classList.toggle('hidden', !show);
        if (!show) {
            resultsBox.classList.add('hidden');
        }
    }

    function isSelected(userId) {
        return selectedUsers.some(function (user) {
            return String(user.id) === String(userId);
        });
    }

    function syncHiddenInput() {
        hiddenInput.value = selectedUsers.map(function (user) {
            return String(user.id);
        }).join(',');
    }

    function removeSelectedUser(userId) {
        selectedUsers = selectedUsers.filter(function (user) {
            return String(user.id) !== String(userId);
        });
        renderSelectedUsers();
    }

    function renderSelectedUsers() {
        selectedWrap.innerHTML = '';
        syncHiddenInput();
        if (!selectedUsers.length) {
            return;
        }
        selectedUsers.forEach(function (user) {
            var chip = document.createElement('div');
            chip.className = 'inline-flex items-center gap-2 px-3 py-1.5 rounded-full bg-blue-50 border border-blue-200 text-sm text-gray-800';
            var chipMain = document.createElement('strong');
            chipMain.textContent = user.name || user.email || '';
            var chipWrap = document.createElement('span');
            chipWrap.appendChild(chipMain);
            if (user.email) {
                var chipEmail = document.createElement('span');
                chipEmail.className = 'text-gray-500';
                chipEmail.textContent = ' (' + user.email + ')';
                chipWrap.appendChild(chipEmail);
            }
            chip.appendChild(chipWrap);
            var removeBtn = document.createElement('button');
            removeBtn.type = 'button';
            removeBtn.className = 'text-red-600 hover:text-red-800 text-xs font-medium';
            removeBtn.textContent = (cfg.t && cfg.t.clearReviewer) || 'Remove';
            removeBtn.addEventListener('click', function () {
                removeSelectedUser(user.id);
            });
            chip.appendChild(removeBtn);
            selectedWrap.appendChild(chip);
        });
    }

    function hideResults() {
        resultsBox.classList.add('hidden');
        resultsBox.innerHTML = '';
    }

    function renderResults(users) {
        resultsBox.innerHTML = '';
        var availableUsers = (users || []).filter(function (user) {
            return !isSelected(user.id);
        });
        if (!availableUsers.length) {
            var empty = document.createElement('div');
            empty.className = 'p-3 text-sm text-gray-500';
            empty.textContent = (cfg.t && cfg.t.noUsersFound) || 'No users found.';
            resultsBox.appendChild(empty);
            resultsBox.classList.remove('hidden');
            return;
        }
        availableUsers.forEach(function (user) {
            var row = document.createElement('button');
            row.type = 'button';
            row.className = 'w-full text-left p-3 hover:bg-gray-100 border-b border-gray-200 last:border-b-0';
            var rowName = document.createElement('div');
            rowName.className = 'text-sm font-medium text-gray-900';
            rowName.textContent = user.name || user.email || '';
            var rowEmail = document.createElement('div');
            rowEmail.className = 'text-xs text-gray-500';
            rowEmail.textContent = user.email || '';
            row.append(rowName, rowEmail);
            row.addEventListener('click', function () {
                if (!isSelected(user.id)) {
                    selectedUsers.push(user);
                    renderSelectedUsers();
                }
                searchInput.value = '';
                hideResults();
            });
            resultsBox.appendChild(row);
        });
        resultsBox.classList.remove('hidden');
    }

    function searchUsers(query) {
        if (!searchUrl) {
            return;
        }
        hdFetch(searchUrl + '?q=' + encodeURIComponent(query), {
            headers: { 'Accept': 'application/json' }
        })
            .then(function (resp) { return resp.json(); })
            .then(function (data) {
                renderResults((data && data.users) || []);
            })
            .catch(function () {
                hideResults();
            });
    }

    modeRadios.forEach(function (radio) {
        radio.addEventListener('change', togglePickerVisibility);
    });

    window.applySubmissionReviewRecipients = function (mode, users) {
        var allowed = mode === 'specific_admin' ? 'specific_admin' : 'fds_member';
        modeRadios.forEach(function (radio) {
            radio.checked = radio.value === allowed;
        });
        selectedUsers = (users || []).map(function (user) {
            return {
                id: user.id,
                name: user.name || user.email || '',
                email: user.email || ''
            };
        }).filter(function (user) {
            return user.id != null && user.id !== '';
        });
        togglePickerVisibility();
        renderSelectedUsers();
    };

    searchInput.addEventListener('input', function () {
        var query = (searchInput.value || '').trim();
        clearTimeout(searchTimer);
        if (query.length < 2) {
            hideResults();
            return;
        }
        searchTimer = setTimeout(function () {
            searchUsers(query);
        }, 250);
    });

    document.addEventListener('click', function (evt) {
        if (!picker.contains(evt.target)) {
            hideResults();
        }
    });

    togglePickerVisibility();
    renderSelectedUsers();
})();
}());
