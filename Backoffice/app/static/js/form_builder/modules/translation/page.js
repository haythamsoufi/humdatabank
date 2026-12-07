// translation-page.js - Wires translation components on the form builder page

import { TranslationModal } from '/static/js/components/translation-modal.js';
import { TranslationMatrix } from '/static/js/components/translation-matrix.js';
import '/static/js/components/translation-utils.js';

function attachQuestionModal() {
  if (!window.TranslationModal || !document.getElementById('question-translations-btn')) return;
  window.TranslationModal.attach({
    openButtonId: 'question-translations-btn',
    modalId: 'translation-modal',
    cssPrefix: 'translation',
    resolveEnglishText: () => (document.getElementById('item-question-label')?.value || ''),
    // Provide per-tab resolvers
    resolveTextsByTab: () => ({
      labels: document.getElementById('item-question-label')?.value || '',
      definitions: document.getElementById('item-question-definition')?.value || ''
    }),
    onSaveHiddenFields: (collectedByTab) => {
      const translationsInput = document.getElementById('item-modal-shared-label-translations');
      const definitionTranslationsInput = document.getElementById('item-modal-definition-translations');
      if (translationsInput) translationsInput.value = JSON.stringify(collectedByTab.labels || {});
      if (definitionTranslationsInput) definitionTranslationsInput.value = JSON.stringify(collectedByTab.definitions || {});
      const translationBtn = document.getElementById('question-translations-btn');
      if (translationBtn) {
        const originalNodes = Array.from(translationBtn.childNodes).map((n) => n.cloneNode(true));
        const restore = () => {
          translationBtn.replaceChildren(...originalNodes.map((n) => n.cloneNode(true)));
        };
        translationBtn.replaceChildren();
        {
          const icon = document.createElement('i');
          icon.className = 'fas fa-check w-4 h-4 mr-1';
          translationBtn.append(icon, document.createTextNode('Saved'));
        }
        translationBtn.classList.add('text-green-600');
        setTimeout(() => { restore(); translationBtn.classList.remove('text-green-600'); }, 2000);
      }
    },
    autoTranslateType: 'form_item',
    tabSuffixes: ['labels', 'definitions'],
    defaultTabSuffix: 'labels',
    // Add custom logic to load existing translations when modal opens
    onModalOpen: () => {
      const questionTypeSelect = document.getElementById('item-question-type-select');
      const questionType = questionTypeSelect ? questionTypeSelect.value : '';
      if (window.ItemModal && typeof window.ItemModal.updateItemTranslationTabLabels === 'function') {
        window.ItemModal.updateItemTranslationTabLabels('question', questionType);
      }
      // Load existing translations from hidden inputs
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const definitionTranslationsInput = document.getElementById('item-modal-definition-translations');

      let labelTranslations = {};
      let definitionTranslations = {};

      if (labelTranslationsInput && labelTranslationsInput.value) {
        try {
          labelTranslations = JSON.parse(labelTranslationsInput.value);
        } catch (e) {
          console.warn('Failed to parse label translations:', e);
        }
      }

      if (definitionTranslationsInput && definitionTranslationsInput.value) {
        try {
          definitionTranslations = JSON.parse(definitionTranslationsInput.value);
        } catch (e) {
          console.warn('Failed to parse definition translations:', e);
        }
      }

      // Populate the modal fields with existing translations
      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('translation', labelTranslations, '', 'labels');
        window.TranslationModalUtils.populateFields('translation', definitionTranslations, '', 'definitions');
      }
    }
  });
}

function attachIndicatorModal() {
  if (!window.TranslationModal || !document.getElementById('indicator-translations-btn')) return;
  window.TranslationModal.attach({
    openButtonId: 'indicator-translations-btn',
    modalId: 'translation-modal',
    cssPrefix: 'translation',
    resolveEnglishText: () => (document.getElementById('item-indicator-label')?.value || ''),
    resolveTextsByTab: () => ({
      labels: document.getElementById('item-indicator-label')?.value || '',
      definitions: document.getElementById('item-indicator-definition')?.value || ''
    }),
    onSaveHiddenFields: (collectedByTab) => {
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const definitionTranslationsInput = document.getElementById('item-modal-definition-translations');
      if (labelTranslationsInput) labelTranslationsInput.value = JSON.stringify(collectedByTab.labels || {});
      if (definitionTranslationsInput) definitionTranslationsInput.value = JSON.stringify(collectedByTab.definitions || {});
      const btn = document.getElementById('indicator-translations-btn');
      if (btn) {
        const originalNodes = Array.from(btn.childNodes).map((n) => n.cloneNode(true));
        const restore = () => {
          btn.replaceChildren(...originalNodes.map((n) => n.cloneNode(true)));
        };
        btn.replaceChildren();
        {
          const icon = document.createElement('i');
          icon.className = 'fas fa-check w-4 h-4 mr-1';
          btn.append(icon, document.createTextNode('Saved'));
        }
        btn.classList.add('text-green-600');
        setTimeout(() => { restore(); btn.classList.remove('text-green-600'); }, 2000);
      }
    },
    autoTranslateType: 'form_item',
    tabSuffixes: ['labels', 'definitions'],
    defaultTabSuffix: 'labels',
    onModalOpen: () => {
      if (window.ItemModal && typeof window.ItemModal.updateItemTranslationTabLabels === 'function') {
        window.ItemModal.updateItemTranslationTabLabels('indicator');
      }
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const definitionTranslationsInput = document.getElementById('item-modal-definition-translations');
      let labelTranslations = {};
      let definitionTranslations = {};
      if (labelTranslationsInput && labelTranslationsInput.value) {
        try { labelTranslations = JSON.parse(labelTranslationsInput.value); } catch(e) {}
      }
      if (definitionTranslationsInput && definitionTranslationsInput.value) {
        try { definitionTranslations = JSON.parse(definitionTranslationsInput.value); } catch(e) {}
      }
      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('translation', labelTranslations, '', 'labels');
        window.TranslationModalUtils.populateFields('translation', definitionTranslations, '', 'definitions');
      }
    }
  });
}

function attachSectionModal() {
  if (!window.TranslationModal || !document.getElementById('section-translation-modal')) return;
  window.TranslationModal.attach({
    openButtonId: 'section-name-translations-btn',
    modalId: 'section-translation-modal',
    cssPrefix: 'section',
    hiddenInputSelector: 'input#section-name-translations',
    resolveEnglishText: () => (document.getElementById('section-name-input')?.value || ''),
    autoTranslateType: 'section_name'
  });
}

function attachTemplateNameModal() {
  if (!window.TranslationModal || !document.getElementById('template-name-translations-modal')) return;

  const readJson = window.readJson || function readJson(elementId, fallback) {
    try {
      const el = document.getElementById(elementId);
      if (!el || !el.textContent) return fallback;
      return JSON.parse(el.textContent);
    } catch (e) {
      return fallback;
    }
  };

  // Get existing translations from JavaScript data
  const templateData = readJson('template-data', {});
  const existingTranslations = templateData.templateNameTranslations || {};

  window.TranslationModal.attach({
    openButtonId: 'template-name-translations-btn',
    modalId: 'template-name-translations-modal',
    cssPrefix: 'template-name',
    hiddenInputSelector: 'input#template-name-translations',
    resolveEnglishText: () => (document.querySelector('#template-details-form input[name="name"]')?.value || ''),
    onSaveHiddenFields: (collected) => {
      // Update the consolidated hidden field with ISO code keyed translations
      const hiddenField = document.getElementById('template-name-translations');
      if (hiddenField) {
        hiddenField.value = JSON.stringify(collected);
      }
    },
    onModalOpen: () => {
      // Load existing translations from JavaScript data
      if (window.TranslationModalUtils && existingTranslations) {
        window.TranslationModalUtils.populateFields('template-name', existingTranslations);
      }
    },
    autoTranslateType: 'template_name'
  });
}

function attachDocumentModal() {
  if (!window.TranslationModal || !document.getElementById('document-translation-modal')) return;
  window.TranslationModal.attach({
    openButtonId: 'document-translations-btn',
    modalId: 'document-translation-modal',
    cssPrefix: 'document',
    resolveEnglishText: () => (document.getElementById('item-document-label')?.value || ''),
    onSaveHiddenFields: (collectedByTab) => {
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const descriptionTranslationsInput = document.getElementById('item-modal-shared-description-translations');
      if (labelTranslationsInput) labelTranslationsInput.value = JSON.stringify(collectedByTab.labels || {});
      if (descriptionTranslationsInput) descriptionTranslationsInput.value = JSON.stringify(collectedByTab.descriptions || {});
    },
    autoTranslateType: 'document_field',
    tabSuffixes: ['labels', 'descriptions'],
    defaultTabSuffix: 'labels',
    onModalOpen: () => {
      // Load existing translations from shared hidden inputs
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const descriptionTranslationsInput = document.getElementById('item-modal-shared-description-translations');

      let labelTranslations = {};
      let descriptionTranslations = {};

      if (labelTranslationsInput && labelTranslationsInput.value) {
        try { labelTranslations = JSON.parse(labelTranslationsInput.value); } catch (_e) {}
      }
      if (descriptionTranslationsInput && descriptionTranslationsInput.value) {
        try { descriptionTranslations = JSON.parse(descriptionTranslationsInput.value); } catch (_e) {}
      }

      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('document', labelTranslations, '', 'labels');
        window.TranslationModalUtils.populateFields('document', descriptionTranslations, '', 'descriptions');
      }
    }
  });
}

function attachPluginModal() {
  if (!window.TranslationModal) return;

  const tryAttach = () => {
    const openBtn = document.getElementById('plugin-translations-btn');
    const modal = document.getElementById('plugin-translation-modal');
    if (!openBtn || !modal) return false;
    if (openBtn.dataset.pluginTranslationAttached === 'true') return true;

    window.TranslationModal.attach({
      openButtonId: 'plugin-translations-btn',
      modalId: 'plugin-translation-modal',
      cssPrefix: 'plugin',
      resolveEnglishText: () => (document.getElementById('item-plugin-label')?.value || ''),
      resolveTextsByTab: () => ({
        labels: document.getElementById('item-plugin-label')?.value || '',
        descriptions: document.getElementById('item-plugin-description')?.value || ''
      }),
      onSaveHiddenFields: (collectedByTab) => {
        const labelTranslationsInput = document.getElementById('item-plugin-label-translations');
        const descriptionTranslationsInput = document.getElementById('item-plugin-description-translations');
        if (labelTranslationsInput) labelTranslationsInput.value = JSON.stringify(collectedByTab.labels || {});
        if (descriptionTranslationsInput) descriptionTranslationsInput.value = JSON.stringify(collectedByTab.descriptions || {});
      },
      autoTranslateType: 'form_item',
      tabSuffixes: ['labels', 'descriptions'],
      defaultTabSuffix: 'labels',
      onModalOpen: () => {
        const labelTranslationsInput = document.getElementById('item-plugin-label-translations');
        const descriptionTranslationsInput = document.getElementById('item-plugin-description-translations');
        let labelTranslations = {};
        let descriptionTranslations = {};
        if (labelTranslationsInput && labelTranslationsInput.value) {
          try { labelTranslations = JSON.parse(labelTranslationsInput.value); } catch (_e) {}
        }
        if (descriptionTranslationsInput && descriptionTranslationsInput.value) {
          try { descriptionTranslations = JSON.parse(descriptionTranslationsInput.value); } catch (_e) {}
        }
        if (window.TranslationModalUtils) {
          window.TranslationModalUtils.populateFields('plugin', labelTranslations, '', 'labels');
          window.TranslationModalUtils.populateFields('plugin', descriptionTranslations, '', 'descriptions');
        }
      }
    });

    openBtn.dataset.pluginTranslationAttached = 'true';
    return true;
  };

  tryAttach();
  window.attachPluginTranslationModalLazy = tryAttach;
}

function attachImageModal() {
  if (!window.TranslationModal || !document.getElementById('image-translation-modal')) return;
  window.TranslationModal.attach({
    openButtonId: 'image-translations-btn',
    modalId: 'image-translation-modal',
    cssPrefix: 'image',
    resolveEnglishText: () => (document.getElementById('item-image-caption')?.value || ''),
    onSaveHiddenFields: (collectedByTab) => {
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const descriptionTranslationsInput = document.getElementById('item-modal-shared-description-translations');
      if (labelTranslationsInput) labelTranslationsInput.value = JSON.stringify(collectedByTab.labels || {});
      if (descriptionTranslationsInput) descriptionTranslationsInput.value = JSON.stringify(collectedByTab.descriptions || {});
    },
    autoTranslateType: 'form_item',
    tabSuffixes: ['labels', 'descriptions'],
    defaultTabSuffix: 'labels',
    onModalOpen: () => {
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const descriptionTranslationsInput = document.getElementById('item-modal-shared-description-translations');
      let labelTranslations = {};
      let descriptionTranslations = {};
      if (labelTranslationsInput && labelTranslationsInput.value) {
        try { labelTranslations = JSON.parse(labelTranslationsInput.value); } catch (_e) {}
      }
      if (descriptionTranslationsInput && descriptionTranslationsInput.value) {
        try { descriptionTranslations = JSON.parse(descriptionTranslationsInput.value); } catch (_e) {}
      }
      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('image', labelTranslations, '', 'labels');
        window.TranslationModalUtils.populateFields('image', descriptionTranslations, '', 'descriptions');
      }
    }
  });
}

function attachDiscussionModal() {
  if (!window.TranslationModal || !document.getElementById('discussion-translation-modal')) return;
  window.TranslationModal.attach({
    openButtonId: 'discussion-translations-btn',
    modalId: 'discussion-translation-modal',
    cssPrefix: 'discussion',
    resolveEnglishText: () => (document.getElementById('item-discussion-title')?.value || ''),
    onSaveHiddenFields: (collectedByTab) => {
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const descriptionTranslationsInput = document.getElementById('item-modal-shared-description-translations');
      if (labelTranslationsInput) labelTranslationsInput.value = JSON.stringify(collectedByTab.labels || {});
      if (descriptionTranslationsInput) descriptionTranslationsInput.value = JSON.stringify(collectedByTab.descriptions || {});
    },
    autoTranslateType: 'form_item',
    tabSuffixes: ['labels', 'descriptions'],
    defaultTabSuffix: 'labels',
    onModalOpen: () => {
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const descriptionTranslationsInput = document.getElementById('item-modal-shared-description-translations');
      let labelTranslations = {};
      let descriptionTranslations = {};
      if (labelTranslationsInput && labelTranslationsInput.value) {
        try { labelTranslations = JSON.parse(labelTranslationsInput.value); } catch (_e) {}
      }
      if (descriptionTranslationsInput && descriptionTranslationsInput.value) {
        try { descriptionTranslations = JSON.parse(descriptionTranslationsInput.value); } catch (_e) {}
      }
      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('discussion', labelTranslations, '', 'labels');
        window.TranslationModalUtils.populateFields('discussion', descriptionTranslations, '', 'descriptions');
      }
    }
  });
}

function attachMatrixLabelModal() {
  // Use dedicated matrix translation modal
  if (!window.TranslationModal || !document.getElementById('matrix-translations-btn')) return;
  window.TranslationModal.attach({
    openButtonId: 'matrix-translations-btn',
    modalId: 'matrix-translation-modal',
    cssPrefix: 'matrix',
    resolveEnglishText: () => (document.getElementById('item-matrix-label')?.value || ''),
    onSaveHiddenFields: (collectedByTab) => {
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const descriptionTranslationsInput = document.getElementById('item-modal-shared-description-translations');
      if (labelTranslationsInput) labelTranslationsInput.value = JSON.stringify(collectedByTab.labels || {});
      if (descriptionTranslationsInput) descriptionTranslationsInput.value = JSON.stringify(collectedByTab.descriptions || {});
    },
    autoTranslateType: 'form_item',
    tabSuffixes: ['labels', 'descriptions'],
    defaultTabSuffix: 'labels',
    onModalOpen: () => {
      // Load existing translations from shared hidden inputs
      const labelTranslationsInput = document.getElementById('item-modal-shared-label-translations');
      const descriptionTranslationsInput = document.getElementById('item-modal-shared-description-translations');

      let labelTranslations = {};
      let descriptionTranslations = {};

      if (labelTranslationsInput && labelTranslationsInput.value) {
        try { labelTranslations = JSON.parse(labelTranslationsInput.value); } catch (_e) {}
      }
      if (descriptionTranslationsInput && descriptionTranslationsInput.value) {
        try { descriptionTranslations = JSON.parse(descriptionTranslationsInput.value); } catch (_e) {}
      }

      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('matrix', labelTranslations, '', 'labels');
        window.TranslationModalUtils.populateFields('matrix', descriptionTranslations, '', 'descriptions');
      }
    }
  });
}

function attachMatrixLegendTextModal() {
  // Translation modal for matrix legend text
  if (!window.TranslationModal || !document.getElementById('matrix-legend-text-translations-btn')) return;
  window.TranslationModal.attach({
    openButtonId: 'matrix-legend-text-translations-btn',
    modalId: 'matrix-legend-text-translation-modal',
    cssPrefix: 'matrix-legend-text',
    resolveEnglishText: () => (document.getElementById('matrix-legend-text')?.value || 'Manually added row'),
    onSaveHiddenFields: (collected) => {
      const legendTextTranslationsInput = document.getElementById('matrix-legend-text-translations');
      if (legendTextTranslationsInput) {
        // Store translations (no tabs, just direct translations)
        legendTextTranslationsInput.value = JSON.stringify(collected || {});
      }
      const btn = document.getElementById('matrix-legend-text-translations-btn');
      if (btn) {
        const originalNodes = Array.from(btn.childNodes).map((n) => n.cloneNode(true));
        const restore = () => {
          btn.replaceChildren(...originalNodes.map((n) => n.cloneNode(true)));
        };
        btn.replaceChildren();
        {
          const icon = document.createElement('i');
          icon.className = 'fas fa-check w-4 h-4 mr-1';
          btn.append(icon, document.createTextNode('Saved'));
        }
        btn.classList.add('text-green-600');
        setTimeout(() => { restore(); btn.classList.remove('text-green-600'); }, 2000);
      }
    },
    autoTranslateType: 'form_item',
    onModalOpen: () => {
      const legendTextTranslationsInput = document.getElementById('matrix-legend-text-translations');
      let legendTextTranslations = {};
      if (legendTextTranslationsInput && legendTextTranslationsInput.value) {
        try {
          legendTextTranslations = JSON.parse(legendTextTranslationsInput.value);
        } catch (e) {
          console.warn('Failed to parse legend text translations:', e);
        }
      }
      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('matrix-legend-text', legendTextTranslations);
      }
    }
  });
}

function attachMatrixSearchPlaceholderModal() {
  if (!window.TranslationModal || !document.getElementById('matrix-search-placeholder-translations-btn')) return;
  window.TranslationModal.attach({
    openButtonId: 'matrix-search-placeholder-translations-btn',
    modalId: 'matrix-search-placeholder-translation-modal',
    cssPrefix: 'matrix-search-placeholder',
    resolveEnglishText: () => (document.getElementById('matrix-search-placeholder')?.value || 'Search and select a row to add...'),
    onSaveHiddenFields: (collected) => {
      const input = document.getElementById('matrix-search-placeholder-translations');
      if (input) input.value = JSON.stringify(collected || {});
      const btn = document.getElementById('matrix-search-placeholder-translations-btn');
      if (btn) {
        const originalNodes = Array.from(btn.childNodes).map(n => n.cloneNode(true));
        const restore = () => {
          btn.replaceChildren(...originalNodes.map(n => n.cloneNode(true)));
        };
        btn.replaceChildren();
        {
          const icon = document.createElement('i');
          icon.className = 'fas fa-check w-4 h-4 mr-1';
          btn.append(icon, document.createTextNode('Saved'));
        }
        btn.classList.add('text-green-600');
        setTimeout(() => { restore(); btn.classList.remove('text-green-600'); }, 2000);
      }
    },
    autoTranslateType: 'form_item',
    onModalOpen: () => {
      const input = document.getElementById('matrix-search-placeholder-translations');
      let translations = {};
      if (input && input.value) {
        try { translations = JSON.parse(input.value); } catch (e) {}
      }
      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('matrix-search-placeholder', translations);
      }
    }
  });
}

function attachItemValidationMessageModal() {
  if (!window.TranslationModal || !document.getElementById('item-validation-message-translations-btn')) return;
  window.TranslationModal.attach({
    openButtonId: 'item-validation-message-translations-btn',
    modalId: 'item-validation-message-translation-modal',
    cssPrefix: 'item-validation-message',
    resolveEnglishText: () => (document.getElementById('item-validation-message')?.value || ''),
    onSaveHiddenFields: (collected) => {
      const input = document.getElementById('item-validation-message-translations');
      if (input) input.value = JSON.stringify(collected || {});
      const btn = document.getElementById('item-validation-message-translations-btn');
      if (btn) {
        const originalNodes = Array.from(btn.childNodes).map(n => n.cloneNode(true));
        const restore = () => {
          btn.replaceChildren(...originalNodes.map(n => n.cloneNode(true)));
        };
        btn.replaceChildren();
        {
          const icon = document.createElement('i');
          icon.className = 'fas fa-check w-4 h-4 mr-1';
          btn.append(icon, document.createTextNode('Saved'));
        }
        btn.classList.add('text-green-600');
        setTimeout(() => { restore(); btn.classList.remove('text-green-600'); }, 2000);
      }
    },
    autoTranslateType: 'form_item',
    onModalOpen: () => {
      const input = document.getElementById('item-validation-message-translations');
      let translations = {};
      if (input && input.value) {
        try { translations = JSON.parse(input.value); } catch (e) {}
      }
      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('item-validation-message', translations);
      }
    }
  });
}

function attachItemEntryFormHintModal() {
  const defaultHintText =
    'Number format: Use "." for decimals and "," for thousands (e.g. 1,234.56). Values are rounded to each column\'s allowed decimal places.';
  if (!window.TranslationModal || !document.getElementById('item-entry-form-hint-text-translations-btn')) return;
  window.TranslationModal.attach({
    openButtonId: 'item-entry-form-hint-text-translations-btn',
    modalId: 'item-entry-form-hint-text-translation-modal',
    cssPrefix: 'item-entry-form-hint-text',
    resolveEnglishText: () => (document.getElementById('item-entry-form-hint-text')?.value || defaultHintText),
    onSaveHiddenFields: (collected) => {
      const input = document.getElementById('item-entry-form-hint-text-translations');
      if (input) input.value = JSON.stringify(collected || {});
      const btn = document.getElementById('item-entry-form-hint-text-translations-btn');
      if (btn) {
        const originalNodes = Array.from(btn.childNodes).map(n => n.cloneNode(true));
        const restore = () => {
          btn.replaceChildren(...originalNodes.map(n => n.cloneNode(true)));
        };
        btn.replaceChildren();
        {
          const icon = document.createElement('i');
          icon.className = 'fas fa-check w-4 h-4 mr-1';
          btn.append(icon, document.createTextNode('Saved'));
        }
        btn.classList.add('text-green-600');
        setTimeout(() => { restore(); btn.classList.remove('text-green-600'); }, 2000);
      }
    },
    autoTranslateType: 'form_item',
    onModalOpen: () => {
      const input = document.getElementById('item-entry-form-hint-text-translations');
      let translations = {};
      if (input && input.value) {
        try { translations = JSON.parse(input.value); } catch (e) {}
      }
      if (window.TranslationModalUtils) {
        window.TranslationModalUtils.populateFields('item-entry-form-hint-text', translations);
      }
    }
  });
}

function attachMatrixVariableTooltipLabelModals() {
  const attachOne = ({
    openButtonId,
    modalId,
    cssPrefix,
    textInputId,
    hiddenInputId,
    defaultText,
  }) => {
    if (!window.TranslationModal || !document.getElementById(openButtonId)) return;
    window.TranslationModal.attach({
      openButtonId,
      modalId,
      cssPrefix,
      resolveEnglishText: () => (document.getElementById(textInputId)?.value || defaultText),
      onSaveHiddenFields: (collected) => {
        const input = document.getElementById(hiddenInputId);
        if (input) input.value = JSON.stringify(collected || {});
        const btn = document.getElementById(openButtonId);
        if (btn) {
          const originalNodes = Array.from(btn.childNodes).map((n) => n.cloneNode(true));
          const restore = () => {
            btn.replaceChildren(...originalNodes.map((n) => n.cloneNode(true)));
          };
          btn.replaceChildren();
          {
            const icon = document.createElement('i');
            icon.className = 'fas fa-check w-4 h-4 mr-1';
            btn.append(icon, document.createTextNode('Saved'));
          }
          btn.classList.add('text-green-600');
          setTimeout(() => { restore(); btn.classList.remove('text-green-600'); }, 2000);
        }
      },
      autoTranslateType: 'form_item',
      onModalOpen: () => {
        const input = document.getElementById(hiddenInputId);
        let translations = {};
        if (input && input.value) {
          try { translations = JSON.parse(input.value); } catch (e) {}
        }
        if (window.TranslationModalUtils) {
          window.TranslationModalUtils.populateFields(cssPrefix, translations);
        }
      }
    });
  };

  attachOne({
    openButtonId: 'matrix-variable-lookup-tooltip-label-translations-btn',
    modalId: 'matrix-variable-lookup-tooltip-label-translation-modal',
    cssPrefix: 'matrix-variable-lookup-tooltip-label',
    textInputId: 'matrix-variable-lookup-tooltip-label',
    hiddenInputId: 'matrix-variable-lookup-tooltip-label-translations',
    defaultText: window.t('Lookup value'),
  });
  attachOne({
    openButtonId: 'matrix-variable-submitted-tooltip-label-translations-btn',
    modalId: 'matrix-variable-submitted-tooltip-label-translation-modal',
    cssPrefix: 'matrix-variable-submitted-tooltip-label',
    textInputId: 'matrix-variable-submitted-tooltip-label',
    hiddenInputId: 'matrix-variable-submitted-tooltip-label-translations',
    defaultText: window.t('Submitted value'),
  });
}

function attachMatrixColumnHeadersModal() {
  // Matrix-style modal for all column group headers and column headers
  if (!window.TranslationMatrix) return;

  const tryAttach = () => {
    const openBtn = document.getElementById('matrix-column-headers-translations-matrix-btn');
    const modal = document.getElementById('matrix-column-headers-translation-matrix-modal');
    if (!openBtn || !modal) return false;

    if (openBtn.dataset.translationMatrixAttached === 'true') return true;

    const tbodyId = 'matrix-column-headers-translation-matrix-tbody';
    const saveBtnId = 'save-column-headers-matrix-btn';
    const cssPrefix = 'column-headers-matrix';
    const tbody = document.getElementById(tbodyId);
    const saveBtn = document.getElementById(saveBtnId);
    if (!tbody) return false;

    // itemMap: [{type: 'group'|'column', element: DOM node, sourceLabel: string}]
    let currentItemMap = [];

    function generateCells(translations = {}) {
      if (!window.TranslationModalUtils) return [];
      const supportedLanguages = window.TranslationModalUtils.supportedLanguages || [];
      const languageDisplayNames = window.TranslationModalUtils.languageDisplayNames || {};
      const cells = [];

      const enCell = document.createElement('td');
      enCell.className = 'px-4 py-2 border-r border-gray-300';
      const enTextarea = document.createElement('textarea');
      enTextarea.className = 'w-full text-sm border-gray-300 rounded-md focus:ring-blue-500 focus:border-blue-500';
      enTextarea.rows = 2;
      enTextarea.setAttribute('data-language', 'en');
      enTextarea.dataset.enableVariables = 'true';
      enTextarea.placeholder = window.t('English label (supports [assignment_period], etc.)');
      enTextarea.value = translations['en'] || '';
      enCell.appendChild(enTextarea);
      cells.push(enCell);

      supportedLanguages.filter(code => code !== 'en').forEach(code => {
        const cell = document.createElement('td');
        cell.className = 'px-4 py-2 border-r border-gray-300';
        const textarea = document.createElement('textarea');
        textarea.className = 'w-full text-sm border-gray-300 rounded-md focus:ring-blue-500 focus:border-blue-500';
        textarea.rows = 2;
        textarea.setAttribute('data-language', code);
        textarea.dataset.enableVariables = 'true';
        const displayName = languageDisplayNames[code] || code.toUpperCase();
        textarea.placeholder = `${displayName} translation`;
        textarea.value = translations[code] || '';
        if (['ar','fa','he','ur'].includes(code)) {
          textarea.dir = 'rtl';
          textarea.style.fontFamily = "'Tajawal', Arial, sans-serif";
        }
        cell.appendChild(textarea);
        cells.push(cell);
      });
      return cells;
    }

    function populate() {
      const columnsContainer = document.getElementById('matrix-columns-container');
      if (!columnsContainer || !tbody) return [];
      tbody.replaceChildren();
      const map = [];

      // Collapsing only hides rows, never removes them: save and auto-translate pair
      // table rows with `map` by position.
      let groupSeq = 0;
      const collapsedGroups = new Set();
      const applyCollapse = () => {
        tbody.querySelectorAll('tr').forEach(tr => {
          const ancestors = (tr.dataset.ancestors || '').split(',').filter(Boolean);
          tr.classList.toggle('hidden', ancestors.some(id => collapsedGroups.has(id)));
          const groupId = tr.dataset.groupId;
          const toggle = groupId ? tr.querySelector('.matrix-translation-group-toggle') : null;
          if (toggle) {
            const isCollapsed = collapsedGroups.has(groupId);
            toggle.setAttribute('aria-expanded', String(!isCollapsed));
            toggle.title = isCollapsed ? 'Expand group' : window.t('Collapse group');
            const icon = toggle.querySelector('i');
            if (icon) icon.className = isCollapsed ? 'fas fa-chevron-right' : 'fas fa-chevron-down';
          }
        });
      };

      const children = Array.from(columnsContainer.children);
      let hasAnyItem = false;

      children.forEach(child => {
        if (child.classList.contains('matrix-group')) {
          // ── Group header row ──
          const labelInput = child.querySelector('.group-label-text');
          const labelTranslationsInput = child.querySelector('.group-label-translations');
          const groupLabel = labelInput ? labelInput.value.trim() : '';
          if (!groupLabel) return;
          hasAnyItem = true;

          let translations = {};
          if (labelTranslationsInput && labelTranslationsInput.value) {
            try { translations = JSON.parse(labelTranslationsInput.value) || {}; } catch (_) {}
          }
          if (translations && typeof translations === 'object') {
            delete translations.header_color;
            delete translations.header_text_color;
            delete translations.apply_color_to_columns;
            delete translations.apply_color_to_headers;
            delete translations.apply_color_to_cells;
          }

          // Returns this group's id so rows beneath it can be collapsed with it.
          const appendGroupRow = (groupEl, label, groupTranslations, badgeText, indentClass, ancestors = []) => {
            const row = document.createElement('tr');
            row.className = 'border-b border-indigo-200 bg-indigo-50';
            const groupId = `g${++groupSeq}`;
            row.dataset.groupId = groupId;
            row.dataset.ancestors = ancestors.join(',');
            const headerTd = document.createElement('td');
            headerTd.className = 'px-4 py-3 border-r border-gray-300' + (indentClass ? ' ' + indentClass : '');
            const toggle = document.createElement('button');
            toggle.type = 'button';
            toggle.className = 'matrix-translation-group-toggle mr-2 text-indigo-600 hover:text-indigo-800 focus:outline-none';
            toggle.setAttribute('aria-expanded', 'true');
            toggle.title = window.t('Collapse group');
            const toggleIcon = document.createElement('i');
            toggleIcon.className = 'fas fa-chevron-down';
            toggle.appendChild(toggleIcon);
            toggle.addEventListener('click', () => {
              if (collapsedGroups.has(groupId)) collapsedGroups.delete(groupId);
              else collapsedGroups.add(groupId);
              applyCollapse();
            });
            headerTd.appendChild(toggle);
            const badge = document.createElement('span');
            badge.className = 'inline-block px-2 py-0.5 bg-indigo-100 text-indigo-700 text-xs rounded mr-1 font-semibold';
            badge.textContent = badgeText;
            headerTd.appendChild(badge);
            headerTd.appendChild(document.createTextNode(label));
            row.appendChild(headerTd);
            generateCells(groupTranslations).forEach(cell => row.appendChild(cell));
            tbody.appendChild(row);
            map.push({ type: 'group', element: groupEl, sourceLabel: label });
            return groupId;
          };

          const appendColumnRow = (columnDiv, indentClass, ancestors = []) => {
            const textInput = columnDiv.querySelector('.column-text');
            const colTranslationsInput = columnDiv.querySelector('.column-name-translations');
            const columnText = textInput ? textInput.value.trim() : '';
            if (!columnText) return;
            hasAnyItem = true;

            let colTranslations = {};
            if (colTranslationsInput && colTranslationsInput.value) {
              try { colTranslations = JSON.parse(colTranslationsInput.value) || {}; } catch (_) {}
            }

            const colRow = document.createElement('tr');
            colRow.className = 'border-b border-gray-200 hover:bg-gray-50';
            colRow.dataset.ancestors = ancestors.join(',');
            const codeTd = document.createElement('td');
            codeTd.className = 'px-4 py-3 text-sm text-gray-700 border-r border-gray-300 ' + indentClass;
            codeTd.textContent = '↳ ' + columnText;
            colRow.appendChild(codeTd);
            generateCells(colTranslations).forEach(cell => colRow.appendChild(cell));
            tbody.appendChild(colRow);
            map.push({ type: 'column', element: columnDiv, sourceLabel: columnText });
          };

          const groupRowId = appendGroupRow(child, groupLabel, translations, 'Group', '');

          // ── Columns and subgroups inside this group, in builder order ──
          const groupList = child.querySelector(':scope > .matrix-group-columns');
          Array.from(groupList ? groupList.children : []).forEach(groupChild => {
            if (groupChild.classList.contains('matrix-column')) {
              appendColumnRow(groupChild, 'pl-8', [groupRowId]);
            } else if (groupChild.classList.contains('matrix-group')) {
              const subLabelInput = groupChild.querySelector(':scope > .matrix-group-header .group-label-text');
              const subLabel = subLabelInput ? subLabelInput.value.trim() : '';
              if (!subLabel) return;
              hasAnyItem = true;
              const subTranslationsInput = groupChild.querySelector(':scope > .matrix-group-header .group-label-translations');
              let subTranslations = {};
              if (subTranslationsInput && subTranslationsInput.value) {
                try { subTranslations = JSON.parse(subTranslationsInput.value) || {}; } catch (_) {}
              }
              if (subTranslations && typeof subTranslations === 'object') {
                delete subTranslations.header_color;
                delete subTranslations.header_text_color;
                delete subTranslations.apply_color_to_columns;
                delete subTranslations.apply_color_to_headers;
                delete subTranslations.apply_color_to_cells;
              }
              const subRowId = appendGroupRow(groupChild, subLabel, subTranslations, 'Subgroup', 'pl-8', [groupRowId]);
              groupChild.querySelectorAll(':scope > .matrix-group-columns > .matrix-column').forEach(columnDiv => {
                appendColumnRow(columnDiv, 'pl-12', [groupRowId, subRowId]);
              });
            }
          });

        } else if (child.classList.contains('matrix-column')) {
          // ── Standalone column row ──
          const textInput = child.querySelector('.column-text');
          const translationsInput = child.querySelector('.column-name-translations');
          const columnText = textInput ? textInput.value.trim() : '';
          if (!columnText) return;
          hasAnyItem = true;

          let translations = {};
          if (translationsInput && translationsInput.value) {
            try { translations = JSON.parse(translationsInput.value) || {}; } catch (_) {}
          }

          const row = document.createElement('tr');
          row.className = 'border-b border-gray-200 hover:bg-gray-50';
          const codeTd = document.createElement('td');
          codeTd.className = 'px-4 py-3 text-sm font-medium text-gray-900 border-r border-gray-300';
          codeTd.textContent = columnText;
          row.appendChild(codeTd);
          generateCells(translations).forEach(cell => row.appendChild(cell));
          tbody.appendChild(row);
          map.push({ type: 'column', element: child, sourceLabel: columnText });
        }
      });

      if (!hasAnyItem) {
        const row = document.createElement('tr');
        const cell = document.createElement('td');
        cell.colSpan = 100;
        cell.className = 'px-4 py-3 text-sm text-gray-500 text-center';
        cell.textContent = window.t('No columns or groups found. Please add at least one column or group first.');
        row.appendChild(cell);
        tbody.appendChild(row);
      }

      return map;
    }

    openBtn.addEventListener('click', function() {
      currentItemMap = populate();
      modal.classList.remove('hidden');
    });

    if (saveBtn) {
      saveBtn.addEventListener('click', function() {
        const matrixRows = Array.from(tbody.querySelectorAll('tr'));
        matrixRows.forEach((matrixRow, index) => {
          const item = currentItemMap[index];
          if (!item) return;

          const translations = {};
          matrixRow.querySelectorAll('textarea[data-language]').forEach(textarea => {
            const language = textarea.dataset.language;
            const value = textarea.value.trim();
            if (value) translations[language] = value;
          });

          if (item.type === 'group') {
            const translationsInput = item.element.querySelector('.group-label-translations');
            if (translationsInput) translationsInput.value = JSON.stringify(translations);
          } else {
            const translationsInput = item.element.querySelector('.column-name-translations');
            if (translationsInput) translationsInput.value = JSON.stringify(translations);
          }
        });

        // Trigger matrix config update
        try {
          const columnsContainer = document.getElementById('matrix-columns-container');
          if (columnsContainer) {
            const firstInput = columnsContainer.querySelector('.column-text, .group-label-text');
            if (firstInput) firstInput.dispatchEvent(new Event('change', { bubbles: true }));
          }
        } catch (_e) {}

        modal.classList.add('hidden');
      });
    }

    // Clear all translations
    const clearBtn = document.getElementById(`clear-${cssPrefix}-btn`);
    if (clearBtn) {
      clearBtn.addEventListener('click', function() {
        tbody.querySelectorAll('textarea[data-language]').forEach(textarea => {
          textarea.value = '';
        });
      });
    }

    // Auto-translate all rows (groups + columns)
    const autoBtn = document.getElementById(`auto-translate-${cssPrefix}-btn`);
    if (autoBtn) {
      autoBtn.addEventListener('click', function() {
        if (currentItemMap.length === 0) return;

        const permissionContext = (modal.dataset && modal.dataset.autoTranslatePermissionContext) || '';
        const permissionCode = (modal.dataset && modal.dataset.autoTranslatePermissionCode) || '';

        const originalNodes = Array.from(autoBtn.childNodes).map((n) => n.cloneNode(true));
        const restoreOriginal = () => {
          autoBtn.replaceChildren(...originalNodes.map((n) => n.cloneNode(true)));
        };
        autoBtn.replaceChildren();
        {
          const icon = document.createElement('i');
          icon.className = 'fas fa-spinner fa-spin w-4 h-4 mr-2';
          autoBtn.append(icon, document.createTextNode('Translating...'));
        }
        autoBtn.disabled = true;

        // Build source texts: use English textarea value, fall back to the code/label in first td
        const currentRows = Array.from(tbody.querySelectorAll('tr'));
        const sourceTexts = currentRows.map(row => {
          const enTextarea = row.querySelector('textarea[data-language="en"]');
          if (enTextarea && enTextarea.value.trim()) return enTextarea.value.trim();
          const codeTd = row.querySelector('td');
          // strip the "↳ " prefix for group-child column rows
          return codeTd ? codeTd.textContent.replace(/^↳\s*/, '').replace(/^Group\s*/, '').trim() : '';
        }).filter(t => t.trim());

        if (sourceTexts.length === 0) {
          restoreOriginal();
          autoBtn.disabled = false;
          return;
        }

        Promise.all(sourceTexts.map(text =>
          (window.AutoTranslateService && typeof window.AutoTranslateService.translate === 'function'
            ? window.AutoTranslateService.translate({
                type: 'form_item',
                permission_context: permissionContext,
                permission_code: permissionCode,
                text,
                target_languages: window.TranslationModalUtils ? window.TranslationModalUtils.getTargetLanguages() : []
              })
            : Promise.reject(new Error(window.t('AutoTranslateService not loaded')))
          ).catch(() => null)
        )).then(results => {
          const rows = Array.from(tbody.querySelectorAll('tr'));
          results.forEach((data, index) => {
            if (!data) return;
            const row = rows[index];
            if (!row) return;
            const translations = (data.translations && data.translations.label_translations) || data.translations || {};
            row.querySelectorAll('textarea[data-language]').forEach(textarea => {
              const lang = textarea.dataset.language;
              if (translations[lang]) textarea.value = translations[lang];
            });
          });
          restoreOriginal();
          autoBtn.disabled = false;
        }).catch(error => {
          window.TranslationModalUtils.showAutoTranslateError(
            autoBtn,
            'Auto Translate All',
            error.message,
            { originalNodes }
          );
        });
      });
    }

    openBtn.dataset.translationMatrixAttached = 'true';
    return true;
  };

  // Try immediately
  tryAttach();

  // Expose for lazy attachment
  window.attachMatrixColumnHeadersModalLazy = tryAttach;
}

function attachMatrixRowHeadersModal() {
  if (!window.TranslationMatrix) return;

  const tryAttach = () => {
    const openBtn = document.getElementById('matrix-row-headers-translations-matrix-btn');
    const modal = document.getElementById('matrix-row-headers-translation-matrix-modal');
    if (!openBtn || !modal) return false;

    if (openBtn.dataset.translationMatrixAttached === 'true') return true;

    const tbodyId = 'matrix-row-headers-translation-matrix-tbody';
    const saveBtnId = 'save-row-headers-matrix-btn';
    const cssPrefix = 'row-headers-matrix';
    const tbody = document.getElementById(tbodyId);
    const saveBtn = document.getElementById(saveBtnId);
    if (!tbody) return false;

    let currentItemMap = [];

    function generateCells(translations = {}) {
      if (!window.TranslationModalUtils) return [];
      const supportedLanguages = window.TranslationModalUtils.supportedLanguages || [];
      const languageDisplayNames = window.TranslationModalUtils.languageDisplayNames || {};
      const cells = [];

      supportedLanguages.filter(code => code !== 'en').forEach(code => {
        const cell = document.createElement('td');
        cell.className = 'px-4 py-2 border-r border-gray-300';
        const textarea = document.createElement('textarea');
        textarea.className = 'w-full text-sm border-gray-300 rounded-md focus:ring-blue-500 focus:border-blue-500';
        textarea.rows = 2;
        textarea.setAttribute('data-language', code);
        textarea.dataset.enableVariables = 'true';
        const displayName = languageDisplayNames[code] || code.toUpperCase();
        textarea.placeholder = `${displayName} translation (supports [assignment_period], etc.)`;
        textarea.value = translations[code] || '';
        if (['ar', 'fa', 'he', 'ur'].includes(code)) {
          textarea.dir = 'rtl';
          textarea.style.fontFamily = "'Tajawal', Arial, sans-serif";
        }
        cell.appendChild(textarea);
        cells.push(cell);
      });
      return cells;
    }

    function populate() {
      const rowsContainer = document.getElementById('matrix-rows-container');
      if (!rowsContainer || !tbody) return [];
      tbody.replaceChildren();
      const map = [];
      let hasAnyItem = false;

      Array.from(rowsContainer.querySelectorAll('.matrix-row')).forEach(rowDiv => {
        const textInput = rowDiv.querySelector('.row-text');
        const translationsInput = rowDiv.querySelector('.row-name-translations');
        const rowText = textInput ? textInput.value.trim() : '';
        if (!rowText) return;
        hasAnyItem = true;

        let translations = {};
        if (translationsInput && translationsInput.value) {
          try { translations = JSON.parse(translationsInput.value) || {}; } catch (_) {}
        }

        const row = document.createElement('tr');
        row.className = 'border-b border-gray-200 hover:bg-gray-50';
        const labelTd = document.createElement('td');
        labelTd.className = 'px-4 py-3 text-sm font-medium text-gray-900 border-r border-gray-300';
        labelTd.textContent = rowText;
        row.appendChild(labelTd);
        generateCells(translations).forEach(cell => row.appendChild(cell));
        tbody.appendChild(row);
        map.push({ element: rowDiv, sourceLabel: rowText });
      });

      if (!hasAnyItem) {
        const row = document.createElement('tr');
        const cell = document.createElement('td');
        cell.colSpan = 100;
        cell.className = 'px-4 py-3 text-sm text-gray-500 text-center';
        cell.textContent = window.t('No row headers found. Please add at least one row header first.');
        row.appendChild(cell);
        tbody.appendChild(row);
      }

      return map;
    }

    openBtn.addEventListener('click', function() {
      currentItemMap = populate();
      modal.classList.remove('hidden');
    });

    if (saveBtn) {
      saveBtn.addEventListener('click', function() {
        Array.from(tbody.querySelectorAll('tr')).forEach((matrixRow, index) => {
          const item = currentItemMap[index];
          if (!item) return;

          const translations = {};
          matrixRow.querySelectorAll('textarea[data-language]').forEach(textarea => {
            const language = textarea.dataset.language;
            const value = textarea.value.trim();
            if (value) translations[language] = value;
          });

          const translationsInput = item.element.querySelector('.row-name-translations');
          if (translationsInput) translationsInput.value = JSON.stringify(translations);
        });

        // Trigger matrix config update
        try {
          const rowsContainer = document.getElementById('matrix-rows-container');
          if (rowsContainer) {
            const firstInput = rowsContainer.querySelector('.row-text');
            if (firstInput) firstInput.dispatchEvent(new Event('change', { bubbles: true }));
          }
        } catch (_e) {}

        modal.classList.add('hidden');
      });
    }

    // Clear all translations
    const clearBtn = document.getElementById(`clear-${cssPrefix}-btn`);
    if (clearBtn) {
      clearBtn.addEventListener('click', function() {
        tbody.querySelectorAll('textarea[data-language]').forEach(textarea => {
          textarea.value = '';
        });
      });
    }

    // Auto-translate all rows
    const autoBtn = document.getElementById(`auto-translate-${cssPrefix}-btn`);
    if (autoBtn) {
      autoBtn.addEventListener('click', function() {
        if (currentItemMap.length === 0) return;

        const permissionContext = (modal.dataset && modal.dataset.autoTranslatePermissionContext) || '';
        const permissionCode = (modal.dataset && modal.dataset.autoTranslatePermissionCode) || '';

        const originalNodes = Array.from(autoBtn.childNodes).map(n => n.cloneNode(true));
        const restoreOriginal = () => {
          autoBtn.replaceChildren(...originalNodes.map(n => n.cloneNode(true)));
        };
        autoBtn.replaceChildren();
        {
          const icon = document.createElement('i');
          icon.className = 'fas fa-spinner fa-spin w-4 h-4 mr-2';
          autoBtn.append(icon, document.createTextNode('Translating...'));
        }
        autoBtn.disabled = true;

        const currentRows = Array.from(tbody.querySelectorAll('tr'));
        const sourceTexts = currentRows.map(row => {
          const labelTd = row.querySelector('td');
          return labelTd ? labelTd.textContent.trim() : '';
        }).filter(t => t.trim());

        if (sourceTexts.length === 0) {
          restoreOriginal();
          autoBtn.disabled = false;
          return;
        }

        Promise.all(sourceTexts.map(text =>
          (window.AutoTranslateService && typeof window.AutoTranslateService.translate === 'function'
            ? window.AutoTranslateService.translate({
                type: 'form_item',
                permission_context: permissionContext,
                permission_code: permissionCode,
                text,
                target_languages: window.TranslationModalUtils ? window.TranslationModalUtils.getTargetLanguages() : []
              })
            : Promise.reject(new Error(window.t('AutoTranslateService not loaded')))
          ).catch(() => null)
        )).then(results => {
          const rows = Array.from(tbody.querySelectorAll('tr'));
          results.forEach((data, index) => {
            if (!data) return;
            const row = rows[index];
            if (!row) return;
            const translations = (data.translations && data.translations.label_translations) || data.translations || {};
            row.querySelectorAll('textarea[data-language]').forEach(textarea => {
              const lang = textarea.dataset.language;
              if (translations[lang]) textarea.value = translations[lang];
            });
          });
          restoreOriginal();
          autoBtn.disabled = false;
        }).catch(error => {
          window.TranslationModalUtils.showAutoTranslateError(
            autoBtn,
            'Auto Translate All',
            error.message,
            { originalNodes }
          );
        });
      });
    }

    openBtn.dataset.translationMatrixAttached = 'true';
    return true;
  };

  tryAttach();
  window.attachMatrixRowHeadersModalLazy = tryAttach;
}

function attachMatrixModals() {
  if (window.TranslationMatrix) {
    window.TranslationMatrix.attachPages({
      openButtonId: 'page-translations-matrix-btn',
      modalId: 'page-translation-matrix-modal',
      tbodyId: 'page-translation-matrix-tbody',
      saveButtonId: 'save-pages-matrix-btn',
      cssPrefix: 'pages-matrix'
    });
    window.TranslationMatrix.attachOptions({
      openButtonId: 'question-options-translations-matrix-btn',
      modalId: 'question-options-translation-matrix-modal',
      tbodyId: 'question-options-translation-matrix-tbody',
      saveButtonId: 'save-options-matrix-btn',
      cssPrefix: 'options-matrix'
    });
  }
}

function wireAutoTranslatePageHooks() {
  if (!window.getPageSpecificTranslationCounts) {
    window.getPageSpecificTranslationCounts = function() { return {}; };
  }
  if (!window.performPageSpecificTranslation) {
    window.performPageSpecificTranslation = function() {
      const modal = window.autoTranslateModal;
      if (modal) {
        modal.logProgress('No items found that need translation', 'info');
        modal.translationState.isRunning = false;
      }
    };
  }
}

export function attachFormBuilderTranslation() {
  // Ensure we only wire these once even if the module is imported/loaded multiple times.
  if (window.__formBuilderTranslationWired) return;
  window.__formBuilderTranslationWired = true;

  document.addEventListener('DOMContentLoaded', function() {
    attachQuestionModal();
    attachIndicatorModal();
    attachSectionModal();
    attachTemplateNameModal();
    attachDocumentModal();
    attachImageModal();
    attachDiscussionModal();
    attachPluginModal();
    attachMatrixLabelModal();
    attachMatrixLegendTextModal();
    attachMatrixSearchPlaceholderModal();
    attachItemValidationMessageModal();
    attachItemEntryFormHintModal();
    attachMatrixVariableTooltipLabelModals();
    attachMatrixColumnHeadersModal();
    attachMatrixRowHeadersModal();
    attachMatrixModals();
    wireAutoTranslatePageHooks();
  });
}

attachFormBuilderTranslation();
