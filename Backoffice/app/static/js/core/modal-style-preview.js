/**
 * Modal style for the New theme.
 * The New theme sets data-modal-style="editor", which restyles shared popup
 * chrome and switches the Versions and Auto-Translate layouts.
 * Other themes keep the current modal look.
 */
(function () {
    'use strict';

    var DEFAULT_STYLE = 'current';

    function normalize(value) {
        return value === 'editor' ? 'editor' : DEFAULT_STYLE;
    }

    function readActiveStyle() {
        return normalize(document.documentElement.getAttribute('data-modal-style'));
    }

    function applyStyle(style) {
        var next = normalize(style);
        document.documentElement.setAttribute('data-modal-style', next);
        syncEstimate();
        applyVersionsLayout(next);
        return next;
    }

    function syncEstimate() {
        var source = document.getElementById('estimated-time');
        var target = document.getElementById('estimated-time-footer');
        if (source && target) {
            target.textContent = source.textContent;
        }
    }

    function rememberHome(el) {
        if (el && !el._modalStyleHome) {
            el._modalStyleHome = el.parentNode;
            el._modalStyleNext = el.nextSibling;
        }
    }

    function restoreHome(el) {
        if (!el || !el._modalStyleHome) {
            return;
        }
        if (el._modalStyleNext && el._modalStyleNext.parentNode === el._modalStyleHome) {
            el._modalStyleHome.insertBefore(el, el._modalStyleNext);
        } else {
            el._modalStyleHome.appendChild(el);
        }
    }

    function versionRows(modal) {
        return Array.prototype.slice.call(modal.querySelectorAll('.version-modal-current tbody tr[data-version-id]'));
    }

    function restoreVersionsModal(modal) {
        modal.querySelectorAll('[data-version-moved]').forEach(function (el) {
            restoreHome(el);
            el.removeAttribute('data-version-moved');
            el.classList.remove('version-modal__preview');
            var extra = el.querySelector('.version-modal__save-label, span:not(.sr-only)');
            if (el.matches('a[href*="preview"]')) {
                el.querySelectorAll('span').forEach(function (span) {
                    span.remove();
                });
            }
            var saveBtn = el.querySelector('.version-note-save-btn');
            if (saveBtn) {
                saveBtn.classList.add('fb-icon-btn', 'fb-icon-btn--primary', 'hidden');
                saveBtn.classList.remove('btn', 'btn-secondary', 'btn-sm');
                var saveLabel = saveBtn.querySelector('.version-modal__save-label');
                if (saveLabel) {
                    saveLabel.remove();
                }
            }
        });
        var editor = modal.querySelector('.version-modal-editor');
        if (editor) {
            var sidebar = editor.querySelector('.version-modal__sidebar');
            var details = editor.querySelector('.version-modal__details');
            if (sidebar) {
                sidebar.innerHTML = '';
            }
            if (details) {
                details.innerHTML = '';
            }
            editor.hidden = true;
        }
        var current = modal.querySelector('.version-modal-current');
        if (current) {
            current.hidden = false;
        }
    }

    function selectVersion(modal, versionId) {
        modal.querySelectorAll('.version-modal__item').forEach(function (btn) {
            var on = btn.getAttribute('data-version-id') === String(versionId);
            btn.classList.toggle('is-selected', on);
            btn.setAttribute('aria-selected', on ? 'true' : 'false');
        });
        modal.querySelectorAll('.version-modal__detail').forEach(function (panel) {
            if (panel.getAttribute('data-version-id') === String(versionId)) {
                panel.removeAttribute('hidden');
            } else {
                panel.setAttribute('hidden', '');
            }
        });
    }

    function buildVersionsEditor(modal) {
        var editor = modal.querySelector('.version-modal-editor');
        var current = modal.querySelector('.version-modal-current');
        var meta = modal.querySelector('#versions-modal-meta') || document.getElementById('versions-modal-meta');
        if (!editor || !current) {
            return;
        }
        if (meta) {
            ['data-version-title-prefix', 'data-current-version-label', 'data-label-edited', 'data-label-edited-by', 'data-label-migration', 'data-label-note'].forEach(function (attr) {
                if (!modal.getAttribute(attr) && meta.getAttribute(attr)) {
                    modal.setAttribute(attr, meta.getAttribute(attr));
                }
            });
        }
        var sidebar = editor.querySelector('.version-modal__sidebar');
        var details = editor.querySelector('.version-modal__details');
        if (!sidebar || !details) {
            return;
        }
        if (editor.getAttribute('data-built') === '1') {
            current.hidden = true;
            editor.hidden = false;
            return;
        }

        sidebar.innerHTML = '';
        details.innerHTML = '';
        var rows = versionRows(modal);
        var selectedId = null;

        rows.forEach(function (row) {
            var versionId = row.getAttribute('data-version-id');
            var number = row.getAttribute('data-version-number') || '';
            var statusCell = row.children[1];
            var status = (statusCell && statusCell.textContent.trim()) || row.getAttribute('data-version-status') || '';
            var isActive = row.getAttribute('data-version-active') === '1';
            if (isActive || selectedId == null) {
                selectedId = versionId;
            }

            var item = document.createElement('button');
            item.type = 'button';
            item.className = 'version-modal__item';
            item.setAttribute('data-version-id', versionId);
            item.setAttribute('role', 'option');
            item.innerHTML = '<span class="version-modal__item-title"></span><span class="version-modal__item-status"></span>';
            item.querySelector('.version-modal__item-title').textContent = 'V' + number;
            item.querySelector('.version-modal__item-status').textContent = status;
            item.addEventListener('click', function () {
                selectVersion(modal, versionId);
            });
            sidebar.appendChild(item);

            var cells = row.children;
            var panel = document.createElement('div');
            panel.className = 'version-modal__detail';
            panel.setAttribute('data-version-id', versionId);

            var head = document.createElement('div');
            head.className = 'version-modal__detail-head';
            var titleWrap = document.createElement('div');
            var title = document.createElement('h4');
            title.className = 'version-modal__detail-title';
            title.textContent = modal.getAttribute('data-version-title-prefix') + ' ' + number;
            if (isActive) {
                var currentLabel = document.createElement('span');
                currentLabel.className = 'version-modal__current';
                currentLabel.textContent = modal.getAttribute('data-current-version-label') || '';
                title.appendChild(currentLabel);
            }
            titleWrap.appendChild(title);
            head.appendChild(titleWrap);

            var preview = row.querySelector('a[href*="preview"]');
            if (preview) {
                rememberHome(preview);
                preview.classList.add('version-modal__preview');
                preview.setAttribute('data-version-moved', '1');
                var previewLabel = document.createElement('span');
                previewLabel.textContent = preview.getAttribute('title') || preview.getAttribute('aria-label') || '';
                preview.appendChild(previewLabel);
                head.appendChild(preview);
            }
            panel.appendChild(head);

            var meta = document.createElement('div');
            meta.className = 'version-modal__metadata';
            [
                { label: modal.getAttribute('data-label-edited'), valueNode: cells[2] },
                { label: modal.getAttribute('data-label-edited-by'), valueNode: cells[3] },
                { label: modal.getAttribute('data-label-migration'), valueNode: cells[5] }
            ].forEach(function (entry) {
                var block = document.createElement('div');
                var label = document.createElement('span');
                label.className = 'version-modal__meta-label';
                label.textContent = entry.label || '';
                var value = document.createElement('div');
                value.className = 'version-modal__meta-value';
                if (entry.valueNode) {
                    value.innerHTML = entry.valueNode.innerHTML;
                }
                block.appendChild(label);
                block.appendChild(value);
                meta.appendChild(block);
            });
            panel.appendChild(meta);

            var noteLabel = document.createElement('label');
            noteLabel.className = 'version-modal__note-label';
            noteLabel.textContent = modal.getAttribute('data-label-note') || '';
            panel.appendChild(noteLabel);

            var noteForm = row.querySelector('form[id^="version-note-form-"]');
            if (noteForm) {
                rememberHome(noteForm);
                noteForm.setAttribute('data-version-moved', '1');
                var saveBtn = noteForm.querySelector('.version-note-save-btn');
                if (saveBtn) {
                    saveBtn.classList.remove('fb-icon-btn', 'fb-icon-btn--primary', 'hidden');
                    saveBtn.classList.add('btn', 'btn-secondary', 'btn-sm');
                    if (!saveBtn.querySelector('.version-modal__save-label')) {
                        var saveLabel = document.createElement('span');
                        saveLabel.className = 'version-modal__save-label';
                        saveLabel.textContent = saveBtn.getAttribute('aria-label') || '';
                        saveBtn.appendChild(saveLabel);
                    }
                }
                panel.appendChild(noteForm);
            }

            var actions = document.createElement('div');
            actions.className = 'version-modal__actions';
            row.querySelectorAll('form[method="GET"], a[href*="field_mapping"], form[class*="deploy-version-form-"], form[class*="delete-version-form-"]').forEach(function (el) {
                rememberHome(el);
                el.setAttribute('data-version-moved', '1');
                actions.appendChild(el);
            });
            if (actions.childNodes.length) {
                panel.appendChild(actions);
            }

            details.appendChild(panel);
        });

        editor.setAttribute('data-built', '1');
        current.hidden = true;
        editor.hidden = false;
        if (selectedId != null) {
            selectVersion(modal, selectedId);
        }
    }

    function applyVersionsLayout(style) {
        var modal = document.getElementById('versions-modal');
        if (!modal) {
            return;
        }
        var editor = modal.querySelector('.version-modal-editor');
        if (editor) {
            editor.removeAttribute('data-built');
        }
        restoreVersionsModal(modal);
        if (style === 'editor') {
            buildVersionsEditor(modal);
        }
    }

    function init() {
        if (window.__modalStylePreviewInit) {
            applyStyle(readActiveStyle());
            return;
        }
        window.__modalStylePreviewInit = true;
        applyStyle(readActiveStyle());

        document.addEventListener('uiStylePreview:theme', function () {
            applyStyle(readActiveStyle());
        });

        var estimate = document.getElementById('estimated-time');
        if (estimate && window.MutationObserver) {
            new MutationObserver(syncEstimate).observe(estimate, { childList: true, characterData: true, subtree: true });
        }

        document.addEventListener('formBuilder:domUpdated', function () {
            applyVersionsLayout(readActiveStyle());
        });

        window.ModalStylePreview = {
            refresh: function () {
                applyStyle(readActiveStyle());
            }
        };
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
