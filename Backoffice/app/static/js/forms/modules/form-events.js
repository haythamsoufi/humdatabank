// Centralizes form-level custom events
import { triggerSave, saveFormBeforeSubmit } from './ajax-save.js';
import { debugLog } from './debug.js';

const MODULE_NAME = 'form-events';
const _t = (k) => (typeof window.t === 'function' ? window.t(k) : k);

export function initFormEvents() {
  const form = document.getElementById('focalDataEntryForm');
  if (!form) return;

  function showSubmittingMessage() {
    if (typeof window.showFlashMessage === 'function') {
      window.showFlashMessage(_t('Submitting form…'), 'info');
    }
  }

  function showSavingBeforeSubmitMessage() {
    if (typeof window.showFlashMessage === 'function') {
      window.showFlashMessage(_t('Saving your latest changes…'), 'info');
    }
  }

  function showSavedBeforeSubmitMessage() {
    if (typeof window.showFlashMessage === 'function') {
      window.showFlashMessage(_t('Changes saved.'), 'info');
    }
  }

  // Helper to set/replace hidden action input
  function setHiddenAction(actionValue) {
    const existingActions = form.querySelectorAll('input[name="action"][type="hidden"]');
    existingActions.forEach(input => input.remove());
    const actionInput = document.createElement('input');
    actionInput.type = 'hidden';
    actionInput.name = 'action';
    actionInput.value = actionValue;
    form.appendChild(actionInput);
    return actionValue;
  }

  function getConfirmDialogOptions(button) {
    if (!button) {
      return { message: null, title: _t('Submit Form?'), confirmText: _t('Submit'), action: 'submit' };
    }
    if (window.getConfirmDialogOptions) {
      const opts = window.getConfirmDialogOptions(button, form);
      return {
        message: opts.message,
        title: opts.title,
        confirmText: opts.confirmText,
        action: button.value || 'submit',
      };
    }
    return {
      message: button.getAttribute('data-confirm-message'),
      title: button.getAttribute('data-confirm-title') || _t('Submit Form?'),
      confirmText: button.getAttribute('data-confirm-label') || _t('Submit'),
      action: button.value || 'submit',
    };
  }

  // Add CSRF token refresh functionality for public forms (uses page fetch; admin API not available)
  if (form.closest('[data-is-public-submission="true"]') && typeof window.refreshCsrfFromCurrentPage === 'function') {
    window.refreshCsrfFromCurrentPage();
  }

  // Page submit uses custom scoped validation. Native constraint checks would
  // still see required fields on other pages and block requestSubmit().
  if (form.dataset.pageSubmission === 'true') {
    form.noValidate = true;
  }

  // Save-before-submit (draft save) to prevent data loss:
  // - Save via AJAX (action=save) WITHOUT showing "Progress saved successfully!"
  // - Then re-trigger a real submit (action=submit) so validation + backend submission runs
  //
  // This ensures: if Submit is blocked (frontend or backend), the user's latest changes are still saved.
  form.addEventListener('submit', async function (event) {
    // Only handle the submit action (not save)
    const submitter = event.submitter;
    const hiddenAction = form.querySelector('input[name="action"][type="hidden"]')?.value || null;
    const actionValue =
      (submitter && submitter.name === 'action') ? submitter.value : hiddenAction;

    if (actionValue !== 'submit' && actionValue !== 'submit_page') return;

    // Public forms have no saved draft on the server: a presave POST would be
    // taken as the submission itself.
    if (form.closest('[data-is-public-submission="true"]')) return;

    // Keep page submit and whole-form submit on separate buttons. After
    // presave we must requestSubmit the same kind of button the user clicked.
    const hiddenPageId = form.querySelector('input[name="page_id"]')?.value || '';
    const pageSubmitter = (submitter && submitter.value === 'submit_page')
      ? submitter
      : (actionValue === 'submit_page' && hiddenPageId
        ? form.querySelector(`button[type="submit"][name="action"][value="submit_page"][data-page-id="${hiddenPageId}"]`)
        : null);
    const wholeSubmitBtn = (submitter && submitter.value === 'submit')
      ? submitter
      : form.querySelector('button[type="submit"][name="action"][value="submit"]');
    const submitBtn = actionValue === 'submit_page' ? pageSubmitter : wholeSubmitBtn;

    // If this submit was triggered programmatically by our own flow (presave -> requestSubmit,
    // or CSRF refresh -> requestSubmit), do NOT presave again (prevents loops / duplicate saves).
    if (form.dataset.ifrcInternalSubmit === '1') {
      delete form.dataset.ifrcInternalSubmit;
      debugLog(MODULE_NAME, '🧩 presave intercept: skipping internal submit');
      return;
    }

    // Only presave on *user-intended* submits.
    //
    // - User clicking the real submit button produces a trusted submit event.
    // - Programmatic requestSubmit() (used by our presave chain and CSRF refresh) is not trusted.
    // - For confirmation dialogs, we explicitly mark the next submit as user-intended.
    const forcePresave = form.dataset.ifrcForcePresave === '1';
    if (forcePresave) delete form.dataset.ifrcForcePresave;
    if (!event.isTrusted && !forcePresave) return;

    debugLog(MODULE_NAME, '🧩 presave intercept: submit detected', {
      isTrusted: event.isTrusted,
      forcePresave,
      hasSubmitter: !!submitter,
      submitterName: submitter?.name,
      submitterValue: submitter?.value,
      hasSubmitBtn: !!submitBtn,
      skipPresaveInProgress: form.dataset.ifrcPresaveInProgress === '1',
    });

    // Avoid duplicate presave cycles
    if (form.dataset.ifrcPresaveInProgress === '1') {
      event.preventDefault();
      event.stopPropagation();
      return;
    }

    form.dataset.ifrcPresaveInProgress = '1';

    // We will run a presave; stop the native submit for now.
    event.preventDefault();
    // Stop other submit handlers (validation, CSRF refresh, etc.) for this first attempt.
    // We'll run a real submit after the presave completes.
    try { event.stopImmediatePropagation(); } catch (_) { event.stopPropagation(); }

    // Reset FormSubmitGuard state for this prevented submit, otherwise the follow-up
    // requestSubmit can be blocked as a "duplicate" and/or the submit button can stay stuck.
    try {
      if (window.FormSubmitGuard) {
        if (typeof window.FormSubmitGuard.reset === 'function') {
          window.FormSubmitGuard.reset(form);
        } else if (submitBtn && typeof window.FormSubmitGuard.resetButton === 'function') {
          window.FormSubmitGuard.resetButton(submitBtn);
        }
      }
    } catch (_) { /* no-op */ }

    debugLog(MODULE_NAME, '🧩 presave intercept: prevented submit and reset submit-guard');

    // Collect hidden fields for server clearing before saving
    try {
      if (window.collectHiddenFieldsForSubmission) {
        window.collectHiddenFieldsForSubmission();
      }
    } catch (_) { /* no-op */ }

    showSavingBeforeSubmitMessage();

    try {
      debugLog(MODULE_NAME, '🧩 presave: starting ajax save-before-submit');
      // Save the whole form silently, then submit only the intended action.
      await saveFormBeforeSubmit({
        toast: false,
        action: 'save',
      });
      debugLog(MODULE_NAME, '🧩 presave: ajax save-before-submit complete');
      showSavedBeforeSubmitMessage();

      // Now allow the real submit to proceed
      setHiddenAction(actionValue);
      const sectionId = submitter?.dataset?.sectionId || submitBtn?.dataset?.sectionId;
      if (sectionId) {
        let sectionInput = form.querySelector('input[name="section_id"]');
        if (!sectionInput) {
          sectionInput = document.createElement('input');
          sectionInput.type = 'hidden';
          sectionInput.name = 'section_id';
          form.appendChild(sectionInput);
        }
        sectionInput.value = sectionId;
      }
      const pageId = submitter?.dataset?.pageId || submitBtn?.dataset?.pageId;
      if (pageId) {
        let pageInput = form.querySelector('input[name="page_id"]');
        if (!pageInput) {
          pageInput = document.createElement('input');
          pageInput.type = 'hidden';
          pageInput.name = 'page_id';
          form.appendChild(pageInput);
        }
        pageInput.value = pageId;
      }

      // Make the submit button text clearer on the final submit.
      try {
        if (submitBtn && submitBtn.dataset) {
          submitBtn.dataset.loadingText = _t('Submitting...');
        }
      } catch (_) { /* no-op */ }

      // Ensure no stale submit-guard state remains before the final submit.
      try {
        if (window.FormSubmitGuard && typeof window.FormSubmitGuard.reset === 'function') {
          window.FormSubmitGuard.reset(form);
        }
        if (submitBtn) {
          submitBtn.disabled = false;
          delete submitBtn.dataset.submitGuardActive;
        }
        document.querySelectorAll('.page-submit-btn').forEach((button) => {
          button.disabled = false;
          delete button.dataset.submitGuardActive;
        });
      } catch (_) { /* no-op */ }

      debugLog(MODULE_NAME, '🧩 presave: triggering final submit', {
        usingRequestSubmit: !!form.requestSubmit,
        hasSubmitBtn: !!submitBtn,
      });

      if (form.requestSubmit) {
        // Mark the upcoming submit event as internal so we don't run presave again.
        form.dataset.ifrcInternalSubmit = '1';
        if (submitBtn) form.requestSubmit(submitBtn);
        else form.requestSubmit();
      } else {
        // Fallback: submit without submitter
        form.submit();
      }

      // Watchdog: if submission is prevented but guard wasn't reset, unstick.
      // (Only runs if we remain on this page.)
      setTimeout(() => {
        try {
          const stuck = form.querySelector('[data-submit-guard-active="1"]');
          if (stuck && window.FormSubmitGuard && typeof window.FormSubmitGuard.reset === 'function') {
            debugLog(MODULE_NAME, '🧩 watchdog: submit button still guarded, resetting', { id: stuck.id, name: stuck.name });
            window.FormSubmitGuard.reset(form);
          }
        } catch (_) { /* no-op */ }
      }, 1500);
    } catch (e) {
      debugLog(MODULE_NAME, '🧩 presave: failed', e);
      // Leave the user on the page; explicit Save still works.
      if (typeof window.showFlashMessage === 'function') {
        const msg = (e && e.message) ? String(e.message) : _t('Unknown error');
        window.showFlashMessage(_t('Could not save changes before submitting: ') + msg, 'danger');
      }
    } finally {
      delete form.dataset.ifrcPresaveInProgress;
    }
  }, true); // capture: run before other submit handlers/validation

  // Handle submit button confirmation dialogs
  // Use custom styled dialog instead of native alert
  const confirmSubmitButtons = form.querySelectorAll(
    'button[type="submit"][data-confirm-message]:not(.return-for-revision-trigger):not(.reopen-section-btn):not(.reopen-page-btn):not(.return-section-btn):not(.return-page-btn)'
  );
  confirmSubmitButtons.forEach(button => {
    // Guard against double-initialization (which can cause stacked modals and double submits)
    if (button.dataset.confirmHandlerBound === 'true') return;
    button.dataset.confirmHandlerBound = 'true';

    button.addEventListener('click', function(event) {
      const { message: confirmMessage, title, confirmText, action } = getConfirmDialogOptions(this);
      if (confirmMessage) {
        // If a confirmation is already open for this button, ignore repeat clicks
        if (button.dataset.confirmInProgress === 'true') {
          event.preventDefault();
          event.stopPropagation();
          return false;
        }

        // Prevent default form submission until user confirms
        event.preventDefault();
        event.stopPropagation();

        button.dataset.confirmInProgress = 'true';

        const submitConfirmed = () => {
          const applySectionId = (targetForm) => {
            const sectionId = button.dataset.sectionId;
            if (!sectionId || !targetForm) return;
            let sectionInput = targetForm.querySelector('input[name="section_id"]');
            if (!sectionInput) {
              sectionInput = document.createElement('input');
              sectionInput.type = 'hidden';
              sectionInput.name = 'section_id';
              targetForm.appendChild(sectionInput);
            }
            sectionInput.value = sectionId;
          };
          const applyPageId = (targetForm) => {
            const pageId = button.dataset.pageId;
            if (!pageId || !targetForm) return;
            let pageInput = targetForm.querySelector('input[name="page_id"]');
            if (!pageInput) {
              pageInput = document.createElement('input');
              pageInput.type = 'hidden';
              pageInput.name = 'page_id';
              targetForm.appendChild(pageInput);
            }
            pageInput.value = pageId;
          };
          // This dialog already confirmed. Mark the form before requestSubmit so
          // the document-level confirm handler does not open a second dialog,
          // disable the button, and stop the save-before-submit listener.
          const markUserConfirmed = (targetForm) => {
            if (!targetForm) return;
            targetForm.dataset.confirmed = 'true';
            targetForm.dataset.ifrcForcePresave = '1';
          };
          try {
            const form = document.getElementById('focalDataEntryForm');
            if (form) {
              markUserConfirmed(form);
              setHiddenAction(action);
              applySectionId(form);
              applyPageId(form);
              if (form.requestSubmit) {
                form.requestSubmit(button);
              } else {
                form.submit();
              }
            }
          } catch (error) {
            const form = document.getElementById('focalDataEntryForm');
            if (form) {
              markUserConfirmed(form);
              setHiddenAction(action);
              applySectionId(form);
              applyPageId(form);
              if (form.requestSubmit) {
                form.requestSubmit(button);
              } else {
                form.submit();
              }
            }
          }
          button.dataset.confirmInProgress = 'false';
        };

        // Use custom confirmation dialog with green submit button
        if (window.showSubmitConfirmation) {
          window.showSubmitConfirmation(
            confirmMessage,
            submitConfirmed,
            () => {
              window.__clientLog && window.__clientLog('Submit cancelled by user');
              button.dataset.confirmInProgress = 'false';
            },
            confirmText,
            _t('Cancel'),
            title
          );
        } else if (window.showConfirmation) {
          // Avoid native confirm; use the generic custom confirmation dialog if submit-specific is unavailable
          window.showConfirmation(
            confirmMessage,
            submitConfirmed,
            () => {
              button.dataset.confirmInProgress = 'false';
            },
            confirmText,
            _t('Cancel'),
            title
          );
        } else {
          window.__clientWarn && window.__clientWarn('Custom confirmation dialog not available:', confirmMessage);
          button.dataset.confirmInProgress = 'false';
        }
        return false;
      }
    }, false);
  });

  document.querySelectorAll(
    '.sidebar-scope-actions .approve-page-btn, .sidebar-scope-actions .reopen-section-btn, .sidebar-scope-actions .reopen-page-btn, .sidebar-scope-actions .return-section-btn, .sidebar-scope-actions .return-page-btn'
  ).forEach((button) => {
    if (button.dataset.confirmHandlerBound === 'true') return;
    button.dataset.confirmHandlerBound = 'true';
    button.addEventListener('click', function(event) {
      const formId = button.getAttribute('form');
      const targetForm = formId ? document.getElementById(formId) : null;
      if (!targetForm) {
        event.preventDefault();
        return;
      }
      const { message: confirmMessage, title, confirmText } = getConfirmDialogOptions(this);
      if (!confirmMessage) return;
      event.preventDefault();
      event.stopPropagation();
      const submitScoped = () => {
        targetForm.dataset.confirmed = 'true';
        if (targetForm.requestSubmit) targetForm.requestSubmit();
        else targetForm.submit();
      };
      if (window.showSubmitConfirmation) {
        window.showSubmitConfirmation(confirmMessage, submitScoped, null, confirmText, _t('Cancel'), title);
      } else if (window.showConfirmation) {
        window.showConfirmation(confirmMessage, submitScoped, null, confirmText, _t('Cancel'), title);
      } else {
        submitScoped();
      }
    });
  });

  form.addEventListener('submit', function (event) {
    window.__clientLog && window.__clientLog('Form submit event fired');
    const submitButton = event.submitter;
    window.__clientLog && window.__clientLog('Submitter:', submitButton);

    // If another module (e.g., client-side validation) already blocked submission,
    // do not run submit-side effects (like CSRF refresh + re-submit) as that can
    // cause duplicate submit cycles and duplicate flash/error UI.
    if (event.defaultPrevented) {
      // If another module prevented submission (e.g., form-validation), ensure submit guard resets.
      try {
        if (window.FormSubmitGuard && typeof window.FormSubmitGuard.reset === 'function') {
          window.FormSubmitGuard.reset(form);
        }
      } catch (_) { /* no-op */ }
      debugLog(MODULE_NAME, '🧩 submit bubble: defaultPrevented, reset guard and returning');
      window.__clientLog && window.__clientLog('Submit already prevented; skipping form-events submit handler');
      return;
    }

    // Ensure action is always set in form data based on submitter
    // This handles cases where submitter exists and where form.submit() is called directly
    let actionValue = null;

    if (submitButton && submitButton.name === 'action') {
      actionValue = submitButton.value;
      window.__clientLog && window.__clientLog('Action from submitter:', actionValue);
    } else {
      // If no submitter (form.submit() was called directly), check for existing action input
      const existingActionInput = form.querySelector('input[name="action"][type="hidden"]');
      if (existingActionInput) {
        actionValue = existingActionInput.value;
        window.__clientLog && window.__clientLog('Action from existing input:', actionValue);
      }
    }

    // Default action fallback when none found:
    // - Prefer 'save' if a save submit button exists (non-public forms)
    // - Otherwise default to 'submit'
    if (!actionValue) {
      const hasSaveButton = !!form.querySelector('button[type="submit"][name="action"][value="save"]');
      actionValue = hasSaveButton ? 'save' : 'submit';
      window.__clientLog && window.__clientLog('No action found; defaulting to:', actionValue);
    }

    // Always ensure action is set as a hidden input
    setHiddenAction(actionValue);

    if (actionValue === 'submit') {
      // Refresh CSRF token before submission for public forms
      if (form.closest('[data-is-public-submission="true"]') && form.dataset.csrfRefreshed !== 'true') {
        event.preventDefault();
        const originalSubmitter = submitButton;
        debugLog(MODULE_NAME, '🧩 submit bubble: public form CSRF refresh intercept', { hasSubmitter: !!originalSubmitter });
        (typeof window.refreshCsrfFromCurrentPage === 'function' ? window.refreshCsrfFromCurrentPage() : Promise.resolve(null))
          .then(() => {
            // Mark as refreshed to avoid recursive interception
            form.dataset.csrfRefreshed = 'true';
            setHiddenAction('submit');
            debugLog(MODULE_NAME, '🧩 submit bubble: CSRF refreshed, resubmitting');
            // Use requestSubmit to preserve submitter and trigger validation
            if (form.requestSubmit) {
              // Mark as internal submit so presave won't run again
              form.dataset.ifrcInternalSubmit = '1';
              if (originalSubmitter) {
                form.requestSubmit(originalSubmitter);
              } else {
                form.requestSubmit();
              }
            } else {
              // Fallback: submit normally - action is already set as hidden input
              form.submit();
            }
          })
          .catch(() => {
            // If refresh fails, still proceed with a single submission
            form.dataset.csrfRefreshed = 'true';
            setHiddenAction('submit');
            debugLog(MODULE_NAME, '🧩 submit bubble: CSRF refresh failed, resubmitting anyway');
            if (form.requestSubmit) {
              form.dataset.ifrcInternalSubmit = '1';
              if (originalSubmitter) {
                form.requestSubmit(originalSubmitter);
              } else {
                form.requestSubmit();
              }
            } else {
              form.submit();
            }
          });
        return;
      }

      // Non-public (or already refreshed) submissions: show once here.
      showSubmittingMessage();
      debugLog(MODULE_NAME, '🧩 submit bubble: submitting (non-public or already refreshed)');

      setTimeout(() => {
        document.dispatchEvent(new CustomEvent('formSubmitted', {
          detail: { action: 'submit' }
        }));
      }, 100);
    }
  });

  // Wire FAB buttons (mobile) to submit the form consistently
  // These handlers replace the ones in sidebar-collapse.js to avoid duplication
  const fabSaveBtn = document.getElementById('fab-save-btn');
  if (fabSaveBtn) {
    fabSaveBtn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();

      // Use the same AJAX save function as the main save button
      // First try to trigger click on the original save button (which has the AJAX handler)
      const saveSubmitter = form.querySelector('button[type="submit"][name="action"][value="save"]');
      if (saveSubmitter) {
        // Simulate a click on the original save button to trigger its AJAX save handler
        // This ensures the FAB button uses the exact same function as the main save button
        saveSubmitter.click();
      } else if (typeof triggerSave === 'function') {
        // Fallback: use the exported triggerSave function directly
        triggerSave();
      } else {
        // Last resort: submit form with save action
        setHiddenAction('save');
        if (form.requestSubmit) {
          form.requestSubmit();
        } else {
          form.submit();
        }
      }
    });
  }

  const fabSubmitBtn = document.getElementById('fab-submit-btn');
  if (fabSubmitBtn) {
    fabSubmitBtn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();

      // Page mode: submit only the active page. Whole-form mode: submit or send-for-review.
      const pageMode = form.dataset.pageSubmission === 'true';
      const activeLink = document.querySelector('#sidebar-nav-scroll a.section-link.is-active');
      const activePageId = activeLink?.closest('[data-page-id]')?.dataset?.pageId || '';
      const scopedSubmit = activePageId
        ? document.querySelector(`.page-submit-btn[data-page-id="${activePageId}"]`)
        : null;
      const submitSubmitter = form.querySelector('button[type="submit"][name="action"][value="submit"]');
      const sendForReviewSubmitter = form.querySelector('button[type="submit"][name="action"][value="send_for_review"]');
      const pageSubmitterVisible = scopedSubmit
        && !scopedSubmit.closest('.hidden')
        && !scopedSubmit.disabled;
      const activeSubmitter = pageMode
        ? (pageSubmitterVisible ? scopedSubmit : null)
        : (submitSubmitter || sendForReviewSubmitter);
      if (pageMode && !activeSubmitter) {
        return;
      }
      const activeOptions = getConfirmDialogOptions(activeSubmitter);
      const activeAction = activeOptions.action;

      // Prefer the active submitter's own confirm message; fall back to the FAB menu's submit-confirm
      // only when the action is actually a submission (not a send-for-review).
      const fabMenu = document.getElementById('fab-menu');
      const confirmMessage = activeOptions.message ||
                            (activeAction === 'submit' ? fabMenu?.dataset?.submitConfirm : null) ||
                            null;
      const confirmTitle = activeOptions.title;
      const confirmLabel = activeOptions.confirmText;

      const doSubmit = () => {
        form.dataset.confirmed = 'true';
        if (activeAction === 'submit' || activeAction === 'submit_page') {
          form.dataset.ifrcForcePresave = '1';
        }
        if (activeSubmitter) {
          setHiddenAction(activeAction);
          if (form.requestSubmit) {
            form.requestSubmit(activeSubmitter);
          } else {
            // Fallback: temporarily suppress the confirm attribute to avoid re-prompting
            const prevConfirm = activeSubmitter.getAttribute('data-confirm-message');
            activeSubmitter.removeAttribute('data-confirm-message');
            activeSubmitter.click();
            if (prevConfirm !== null) activeSubmitter.setAttribute('data-confirm-message', prevConfirm);
          }
        } else {
          setHiddenAction(activeAction);
          if (form.requestSubmit) {
            form.requestSubmit();
          } else {
            form.submit();
          }
        }
      };

      if (confirmMessage) {
        // Use custom confirmation dialog with green submit button
        if (window.showSubmitConfirmation) {
          window.showSubmitConfirmation(
            confirmMessage,
            doSubmit,
            () => { window.__clientLog && window.__clientLog('Submit cancelled by user'); },
            confirmLabel,
            _t('Cancel'),
            confirmTitle
          );
          return; // Exit early, submission will happen in callback if confirmed
        } else if (window.showConfirmation) {
          // Avoid native confirm; use generic custom confirmation dialog if submit-specific is unavailable
          window.showConfirmation(
            confirmMessage,
            doSubmit,
            () => { window.__clientLog && window.__clientLog('Submit cancelled by user'); },
            confirmLabel,
            _t('Cancel'),
            confirmTitle
          );
          return; // Exit early; submission will happen in callback if confirmed
        } else {
          window.__clientWarn && window.__clientWarn('Custom confirmation dialog not available:', confirmMessage);
          return;
        }
      }

      // No confirmation needed — proceed directly
      doSubmit();
    });
  }

  // Wire chatbot FAB hover to show/hide the AI action popup above it.
  // The FAB can appear after deferred chatbot load, so retry until it exists.
  const bindChatbotAiHoverMenu = () => {
    const chatbotFAB = document.getElementById('aiChatbotFAB');
    const chatbotAiMenu = document.getElementById('chatbot-ai-hover-menu');
    if (!chatbotFAB || !chatbotAiMenu || chatbotAiMenu.dataset.hoverBound === '1') {
      return !!(chatbotFAB && chatbotAiMenu && chatbotAiMenu.dataset.hoverBound === '1');
    }
    chatbotAiMenu.dataset.hoverBound = '1';

    let hideTimer = null;
    const menuGapFromFab = 16;

    const alignMenuToFab = () => {
      const fabRect = chatbotFAB.getBoundingClientRect();
      const rightOffset = Math.max(0, window.innerWidth - fabRect.right);
      const bottomOffset = Math.max(0, window.innerHeight - fabRect.top + menuGapFromFab);

      chatbotAiMenu.style.right = `${rightOffset}px`;
      chatbotAiMenu.style.bottom = `${bottomOffset}px`;
    };

    const hideMenuImmediately = () => {
      clearTimeout(hideTimer);
      chatbotAiMenu.classList.remove('is-visible');
    };

    const showMenu = () => {
      if (chatbotFAB.classList.contains('chat-open')) return;
      clearTimeout(hideTimer);
      alignMenuToFab();
      chatbotAiMenu.classList.add('is-visible');
    };
    const scheduleHide = () => {
      hideTimer = setTimeout(() => {
        chatbotAiMenu.classList.remove('is-visible');
      }, 200);
    };

    chatbotFAB.addEventListener('mouseenter', showMenu);
    chatbotFAB.addEventListener('mouseleave', scheduleHide);
    chatbotFAB.addEventListener('click', hideMenuImmediately);
    chatbotAiMenu.addEventListener('mouseenter', showMenu);
    chatbotAiMenu.addEventListener('mouseleave', scheduleHide);
    window.addEventListener('resize', alignMenuToFab);
    alignMenuToFab();
    return true;
  };

  if (!bindChatbotAiHoverMenu()) {
    const observer = new MutationObserver(() => {
      if (bindChatbotAiHoverMenu()) observer.disconnect();
    });
    observer.observe(document.body, { childList: true, subtree: true });
    window.setTimeout(() => observer.disconnect(), 30000);
  }

  // Summary + details chips — initialised via initValidationSummaryBanner / initValidationSummaryExport (main.js)
  // Run AI opinions button — directly initialised via initAiOpinions (main.js / ai-opinions.js)
  // Both buttons are identified by their own IDs so no click delegation needed here.
}

// Note: Initialization is handled by main.js to avoid double initialization
// This module is imported and called explicitly in the main initialization sequence
