/* Repeats each cross-cutting indicator when the National Society lists activations. */
(function () {
    var SUM_TOLERANCE = 0.02;
    var SUBMIT_ACTIONS = ['submit', 'send_for_review', 'submit_page'];
    var PENDING_MS = 10000;
    var INIT_TIMEOUT_MS = 5000;

    // Every literal below is listed in core/_js_i18n_strings.html, which is what ships
    // it to the browser. The server check uses the same msgids for its own messages.
    function _t(key) {
        return typeof window.t === 'function' ? window.t(key) : key;
    }
    function nonActivationLabel() { return _t('Non-activation related activities'); }
    function listMessage() { return _t('List each activation. Every cross-cutting indicator is then entered for each one.'); }
    function sumMessage() { return _t('Non-activation and the activation figures must add up to the overall.'); }
    function untitledLabel() { return _t('Untitled activation'); }
    function sliceTitle(row) {
        return row.id === 'non_activation' ? nonActivationLabel() : (row.name || untitledLabel());
    }

    function gateBlock() {
        return document.querySelector('[data-entry-style="activation_gate"]');
    }

    function gateIsYes() {
        var block = gateBlock();
        if (!block || block.classList.contains('relevance-hidden') || block.closest('.relevance-hidden')) {
            return false;
        }
        var yes = block.querySelector('input[value="yes"]');
        return !!(yes && yes.checked);
    }

    function simplifyNameList(section) {
        // The names are still repeat entries, because each activation table is keyed to
        // that entry. Draw them as lines: one question, then an input per name.
        // Drop copies the layout pass left outside the entries. Those copies repeat
        // the whole question.
        Array.prototype.forEach.call(section.querySelectorAll('[data-entry-style="activation_name"]'), function (block) {
            if (block.closest('.repeat-entry')) return;
            var row = block.closest('[data-layout-row]');
            block.remove();
            if (row && !row.querySelector('.form-item-block, .repeat-entry, button')) row.remove();
        });
        var addLabel = section.querySelector('.repeat-add-entry-btn__main span');
        var addText = _t('Add activation');
        if (addLabel && addLabel.textContent !== addText) {
            addLabel.textContent = addText;
        }
    }

    function entryInstanceId(input) {
        var entry = input.closest('.repeat-entry');
        var instance = entry && entry.getAttribute('data-repeat-instance');
        if (instance) return instance;
        var match = String(input.name || '').match(/^repeat_\d+_(\d+)_/);
        return match ? match[1] : (input.name || '');
    }

    function preferredInput(inputs) {
        var visible = inputs.filter(function (el) { return el.offsetParent !== null; })[0];
        if (visible) return { input: visible, visible: true };
        // A page hidden with display:none makes every offsetParent null. An empty
        // twin is often first in the DOM; keep the typed name instead of copying it.
        var filled = inputs.filter(function (el) { return String(el.value || '').trim() !== ''; })[0];
        return { input: filled || inputs[0], visible: false };
    }

    function syncNameGroup(inputs) {
        var picked = preferredInput(inputs);
        if (picked.visible && picked.input) {
            inputs.forEach(function (el) {
                if (el !== picked.input) el.value = picked.input.value;
            });
        }
        return picked.input;
    }

    function readActivations() {
        var section = document.querySelector('[data-entry-key="activation-list"]');
        if (!section || section.classList.contains('relevance-hidden')) {
            return [];
        }
        // Repeat setup has not moved the name into an entry yet. Removing or hiding
        // it now leaves the section with nothing to clone, and restoring the saved
        // entry never finishes.
        if (!section.querySelector('.repeat-entry')) {
            return [];
        }
        simplifyNameList(section);
        // A new repeat entry clones the name field while it is still hidden. Show the
        // field inside the entry only. Walking further up used to unhide a second copy.
        Array.prototype.forEach.call(section.querySelectorAll('.repeat-entry [data-entry-style="activation_name"]'), function (block) {
            block.removeAttribute('data-relevance-condition');
            block.classList.remove('relevance-hidden');
            var column = block;
            while (column && !column.classList.contains('repeat-entry')) {
                column.classList.remove('hidden', 'relevance-hidden');
                column = column.parentElement;
            }
        });
        // The original field stays in the section as well as inside each entry. Keep the copy in the entry.
        Array.prototype.forEach.call(section.querySelectorAll('[data-entry-style="activation_name"]'), function (block) {
            if (!block.closest('.repeat-entry')) block.style.display = 'none';
        });
        // One activation per repeat entry. Twins that share a name stay in sync only
        // while the entry is on screen. A blank name still keeps its entry id so the
        // figures are not thrown away while the name is retyped.
        var entries = {};
        Array.prototype.forEach.call(section.querySelectorAll('[data-entry-style="activation_name"] input[type="text"], [data-entry-style="activation_name"] textarea'), function (el) {
            if (!el.name || el.name.indexOf('repeat_') !== 0) return;
            var id = entryInstanceId(el);
            if (!id) return;
            if (!entries[id]) entries[id] = {};
            (entries[id][el.name] = entries[id][el.name] || []).push(el);
        });
        return Object.keys(entries).map(function (id) {
            var groups = entries[id];
            var names = Object.keys(groups);
            var chosen = names[0];
            names.forEach(function (name) {
                var candidate = preferredInput(groups[name]).input;
                var selected = preferredInput(groups[chosen]).input;
                var candidateText = candidate ? String(candidate.value || '').trim() : '';
                var selectedText = selected ? String(selected.value || '').trim() : '';
                if (candidateText && !selectedText) chosen = name;
            });
            var source = syncNameGroup(groups[chosen]);
            return { id: id, name: source ? String(source.value || '').trim() : '' };
        });
    }

    function storeInput() {
        var block = document.querySelector('[data-entry-style="activation_store"]');
        return block ? block.querySelector('textarea, input') : null;
    }

    function readStore() {
        var input = storeInput();
        if (!input || !input.value) {
            return { names: [], fields: {} };
        }
        try {
            var parsed = JSON.parse(input.value);
            if (!parsed || typeof parsed !== 'object') {
                return { names: [], fields: {} };
            }
            return {
                names: Array.isArray(parsed.names) ? parsed.names : [],
                fields: parsed.fields && typeof parsed.fields === 'object' ? parsed.fields : {}
            };
        } catch (error) {
            return { names: [], fields: {} };
        }
    }

    function originalControl(block) {
        return block.querySelector('.matrix-container:not([data-slice-clone])')
            || block.querySelector('[name^="field_value["]');
    }

    function asNumber(value) {
        if (value && typeof value === 'object') {
            if (value.modified !== undefined && value.modified !== '') return asNumber(value.modified);
            if (value.value !== undefined && value.value !== '') return asNumber(value.value);
            if (value.original !== undefined && value.original !== '') return asNumber(value.original);
            return null;
        }
        if (value === null || value === undefined || String(value).trim() === '') return null;
        var number = parseFloat(String(value).replace(/,/g, ''));
        return isNaN(number) ? null : number;
    }

    function numericColumnNames(control) {
        var container = control && control.classList && control.classList.contains('matrix-container') ? control : null;
        if (!container) return null;
        var parsed;
        try {
            parsed = JSON.parse(container.getAttribute('data-matrix-config') || '{}');
        } catch (error) {
            parsed = {};
        }
        var config = parsed.matrix_config || parsed;
        var columns = Array.isArray(config.columns) ? config.columns : [];
        var names = [];
        columns.forEach(function (column) {
            if (!column || typeof column !== 'object') return;
            var kind = String(column.type || 'number').toLowerCase();
            var name = String(column.name || '');
            if (!name) return;
            if (column.activation_sum === false) return;
            if (kind.indexOf('number') === 0 || kind === 'percentage' || kind === 'currency') names.push(name);
        });
        return names;
    }

    function columnForCell(key, names) {
        var match = '';
        names.forEach(function (name) {
            if (key === name || key.slice(-(name.length + 1)) === '_' + name) {
                if (name.length > match.length) match = name;
            }
        });
        return match;
    }

    function cellMap(value, names) {
        var found = {};
        if (value && typeof value === 'object' && !Array.isArray(value)) {
            Object.keys(value).forEach(function (key) {
                if (!key || key.charAt(0) === '_') return;
                if (names && names.length && !columnForCell(key, names)) return;
                var number = asNumber(value[key]);
                if (number !== null) found[key] = number;
            });
            return found;
        }
        var number = asNumber(value);
        if (number === null) return found;
        found.value = number;
        return found;
    }

    function gapsFor(overall, parts, names) {
        var overallCells = cellMap(overall, names);
        var partMaps = parts.map(function (part) { return cellMap(part, names); });
        var keys = Object.keys(overallCells);
        partMaps.forEach(function (part) {
            Object.keys(part).forEach(function (key) {
                if (keys.indexOf(key) === -1) keys.push(key);
            });
        });
        return keys.filter(function (key) {
            var total = partMaps.reduce(function (sum, part) { return sum + (part[key] || 0); }, 0);
            var expected = overallCells[key] || 0;
            return Math.abs(total - expected) > SUM_TOLERANCE;
        });
    }

    function readMatrix(container) {
        var data = {};
        if (!container) return data;
        Array.prototype.forEach.call(container.querySelectorAll('[data-cell-key]'), function (input) {
            var key = input.dataset.cellKey;
            if (!key) return;
            if (input.type === 'checkbox') {
                if (input.checked) data[key] = 1;
                return;
            }
            if (String(input.value || '').trim() !== '') data[key] = input.value;
        });
        return data;
    }

    function readControl(node) {
        if (!node) return '';
        var matrix = node.classList && node.classList.contains('matrix-container')
            ? node
            : node.querySelector && node.querySelector('.matrix-container');
        if (matrix) return readMatrix(matrix);
        var input = node.matches && node.matches('input, textarea') ? node : node.querySelector('input, textarea');
        return input ? input.value : '';
    }

    function savedSlice(store, itemId, sliceId) {
        var payload = (store.fields || {})[itemId] || {};
        if (sliceId === 'non_activation') return payload.non_activation !== undefined ? payload.non_activation : '';
        var activations = payload.activations || {};
        return activations[sliceId] !== undefined ? activations[sliceId] : '';
    }

    function replaceFieldToken(value, originalId, newId) {
        var from = String(originalId);
        var to = String(newId);
        if (!value || !from) return value;
        var escaped = from.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        var pattern = new RegExp('(^|[^0-9])' + escaped + '(?![0-9])', 'g');
        return String(value).replace(pattern, function (_match, prefix) {
            return prefix + to;
        });
    }

    function retargetElement(el, originalId, newId) {
        if (!el) return;
        if (el.id) el.id = replaceFieldToken(el.id, originalId, newId);
        ['for', 'aria-labelledby', 'aria-describedby', 'aria-controls'].forEach(function (attr) {
            var value = el.getAttribute(attr);
            if (!value) return;
            var next = replaceFieldToken(value, originalId, newId);
            if (next !== value) el.setAttribute(attr, next);
        });
        if (el.getAttribute('data-field-id') === String(originalId)) {
            el.setAttribute('data-field-id', String(newId));
        }
    }

    function displayScalar(raw) {
        var value = raw;
        if (value && typeof value === 'object') {
            if (value.modified !== undefined && value.modified !== '') return value.modified;
            if (value.value !== undefined && value.value !== '') return value.value;
            if (value.original !== undefined && value.original !== '') return value.original;
            return '';
        }
        return value === null || value === undefined ? '' : value;
    }

    function retargetClone(clone, originalId, newId, saved) {
        clone.setAttribute('data-slice-clone', '1');
        if (clone.classList.contains('matrix-container')) {
            retargetElement(clone, originalId, newId);
            Array.prototype.forEach.call(clone.querySelectorAll('[id], [for], [aria-labelledby], [aria-describedby], [aria-controls], [data-field-id]'), function (el) {
                retargetElement(el, originalId, newId);
            });
            Array.prototype.forEach.call(clone.querySelectorAll('[name]'), function (el) {
                el.removeAttribute('name');
            });
            var data = saved && typeof saved === 'object' ? saved : {};
            var hidden = clone.querySelector('input[type="hidden"]');
            if (hidden) hidden.value = JSON.stringify(data);
            Array.prototype.forEach.call(clone.querySelectorAll('[data-cell-key]'), function (input) {
                var key = input.getAttribute('data-cell-key');
                var value = Object.prototype.hasOwnProperty.call(data, key) ? displayScalar(data[key]) : '';
                if (input.type === 'checkbox') {
                    input.checked = value == 1 || value === true || value === '1' || value === 'true';
                } else {
                    input.value = value;
                }
            });
            // Row restore is async. Until it finishes, keep saved keys that are not in the DOM yet.
            clone.setAttribute('data-slice-needs-init', '1');
            clone.setAttribute('data-slice-built', String(Date.now()));
            return;
        }
        var input = clone.matches('input, textarea') ? clone : clone.querySelector('input, textarea');
        if (!input) return;
        input.removeAttribute('name');
        input.id = newId;
        input.value = saved === undefined || saved === null || typeof saved === 'object' ? '' : saved;
    }

    function buildSlice(control, itemId, row, store) {
        var slice = document.createElement('div');
        slice.className = 'ga-activation-slice';
        slice.dataset.slice = row.id;
        var title = document.createElement('p');
        title.className = 'ga-activation-slice__title';
        title.textContent = sliceTitle(row);
        var clone = control.cloneNode(true);
        retargetClone(clone, itemId, itemId + '__' + row.id, savedSlice(store, itemId, row.id));
        slice.appendChild(title);
        slice.appendChild(clone);
        return slice;
    }

    function layout(block, activations, store) {
        var control = originalControl(block);
        if (!control) return false;
        var itemId = block.getAttribute('data-item-id');
        if (!activations) {
            var title = block.querySelector('.ga-overall-title');
            if (title) title.remove();
            Array.prototype.forEach.call(block.querySelectorAll('.ga-activation-slice'), function (el) { el.remove(); });
            var error = block.querySelector('.ga-activation-error');
            if (error) error.remove();
            return false;
        }
        if (!block.querySelector('.ga-overall-title')) {
            var overall = document.createElement('p');
            overall.className = 'ga-overall-title';
            overall.textContent = _t('Overall');
            control.parentNode.insertBefore(overall, control);
        }
        var wanted = [{ id: 'non_activation', name: nonActivationLabel() }].concat(activations);
        var wantedIds = {};
        wanted.forEach(function (row) { wantedIds[row.id] = true; });
        Array.prototype.forEach.call(block.querySelectorAll('.ga-activation-slice'), function (slice) {
            if (!wantedIds[slice.dataset.slice]) slice.remove();
        });
        var changed = false;
        wanted.forEach(function (row) {
            var selector = '.ga-activation-slice[data-slice="' + (window.CSS && CSS.escape ? CSS.escape(row.id) : row.id) + '"]';
            var slice = block.querySelector(selector);
            if (!slice) {
                block.appendChild(buildSlice(control, itemId, row, store));
                changed = true;
            } else {
                var heading = slice.querySelector('.ga-activation-slice__title');
                if (heading) heading.textContent = sliceTitle(row);
            }
        });
        return changed;
    }

    function readSliceValue(slice) {
        if (!slice) return '';
        var matrix = slice.querySelector('.matrix-container');
        if (matrix) return readMatrix(matrix);
        var input = slice.querySelector('input, textarea');
        return input ? input.value : '';
    }

    // A slice counts as still restoring for a short time only. If the matrix module never
    // answers, the user must still be able to clear a cell, so the saved value stops
    // being preferred over an empty one.
    function slicePending(slice) {
        var node = slice && slice.querySelector('[data-slice-needs-init]');
        if (!node) return false;
        var built = parseInt(node.getAttribute('data-slice-built') || '0', 10);
        return !built || Date.now() - built < PENDING_MS;
    }

    function mergePending(previous, current) {
        if (!current || typeof current !== 'object' || Array.isArray(current)) return current;
        var prev = previous && typeof previous === 'object' && !Array.isArray(previous) ? previous : null;
        if (!prev) return current;
        var merged = {};
        Object.keys(prev).forEach(function (key) { merged[key] = prev[key]; });
        Object.keys(current).forEach(function (key) {
            var value = current[key];
            if ((value === '' || value === null || value === undefined) && Object.prototype.hasOwnProperty.call(prev, key)) return;
            merged[key] = value;
        });
        return merged;
    }

    function writeStore(activations) {
        var input = storeInput();
        if (!input) return;
        if (!gateIsYes()) {
            // The answer is no, so the breakdown no longer applies. Clear it here, or the
            // next save keeps figures the form does not show. The server clears it too.
            var empty = '{"names":[],"fields":{}}';
            if (input.value && input.value !== empty) input.value = empty;
            return;
        }
        var previous = readStore();
        var fields = {};
        document.querySelectorAll('[data-entry-style="activation_split"], [data-entry-style="activation_split_repeat"]').forEach(function (block) {
            if (block.closest('.relevance-hidden')) return;
            var itemId = block.getAttribute('data-item-id');
            var control = originalControl(block);
            if (!itemId || !control) return;
            var prevField = (previous.fields || {})[itemId] || {};
            var prevActivations = prevField.activations && typeof prevField.activations === 'object' ? prevField.activations : {};
            var activationsData = {};
            Array.prototype.forEach.call(block.querySelectorAll('.ga-activation-slice'), function (slice) {
                if (slice.dataset.slice === 'non_activation') return;
                var value = readSliceValue(slice);
                if (slicePending(slice)) value = mergePending(prevActivations[slice.dataset.slice], value);
                activationsData[slice.dataset.slice] = value;
            });
            var nonSlice = block.querySelector('[data-slice="non_activation"]');
            var nonValue = readSliceValue(nonSlice);
            if (slicePending(nonSlice)) nonValue = mergePending(prevField.non_activation, nonValue);
            fields[itemId] = {
                non_activation: nonValue,
                activations: activationsData
            };
        });
        input.value = JSON.stringify({ names: activations, fields: fields });
    }

    function valueForCheck(slice, previous) {
        var value = readSliceValue(slice);
        if (slicePending(slice)) return mergePending(previous, value);
        return value;
    }

    function markSums() {
        var previous = readStore();
        document.querySelectorAll('[data-entry-style="activation_split"]').forEach(function (block) {
            if (block.closest('.relevance-hidden') || !block.querySelector('.ga-activation-slice')) {
                var stale = block.querySelector('.ga-activation-error');
                if (stale) stale.remove();
                return;
            }
            var control = originalControl(block);
            var itemId = block.getAttribute('data-item-id');
            var prevField = ((previous.fields || {})[itemId]) || {};
            var prevActivations = prevField.activations && typeof prevField.activations === 'object' ? prevField.activations : {};
            var parts = [valueForCheck(block.querySelector('[data-slice="non_activation"]'), prevField.non_activation)];
            Array.prototype.forEach.call(block.querySelectorAll('.ga-activation-slice'), function (slice) {
                if (slice.dataset.slice !== 'non_activation') parts.push(valueForCheck(slice, prevActivations[slice.dataset.slice]));
            });
            var gaps = gapsFor(readControl(control), parts, numericColumnNames(control));
            var error = block.querySelector('.ga-activation-error');
            if (!gaps.length) {
                if (error) error.remove();
                return;
            }
            if (!error) {
                error = document.createElement('p');
                error.className = 'ga-activation-error';
                error.setAttribute('role', 'alert');
                block.appendChild(error);
            }
            error.textContent = sumMessage();
        });
    }

    function pageError() {
        if (!gateIsYes()) return '';
        if (!readActivations().some(function (row) { return row.name; })) return listMessage();
        var error = document.querySelector('.ga-activation-error');
        return error ? error.textContent : '';
    }

    function ensureBanner(message) {
        var gate = gateBlock();
        if (!gate) return;
        var banner = document.querySelector('.ga-activation-banner');
        if (!message) {
            if (banner) banner.remove();
            return;
        }
        if (!banner) {
            banner = document.createElement('p');
            banner.className = 'ga-activation-banner';
            banner.setAttribute('role', 'alert');
            gate.appendChild(banner);
        }
        banner.textContent = message;
    }

    var syncing = false;
    var resync = false;

    // An entry with no name and no table yet is a fresh "Add activation" row, or one the
    // user deleted the text of before saving. It gets a table once it has a name. An
    // activation that already has a table keeps it while the name is retyped.
    function keepActivation(row) {
        if (row.name) return true;
        var id = window.CSS && CSS.escape ? CSS.escape(row.id) : row.id;
        return !!document.querySelector('.ga-activation-slice[data-slice="' + id + '"]');
    }

    function render() {
        var active = gateIsYes();
        var activations = active ? readActivations().filter(keepActivation) : null;
        var store = readStore();
        document.querySelectorAll('[data-entry-style="activation_split"], [data-entry-style="activation_split_repeat"]').forEach(function (block) {
            if (!active || block.closest('.relevance-hidden')) {
                layout(block, null, store);
                return;
            }
            layout(block, activations, store);
        });
        return { active: active, activations: activations || [] };
    }

    function commit(state) {
        if (!state.active) {
            writeStore([]);
            return;
        }
        writeStore(state.activations);
        markSums();
    }

    function initPendingSlices() {
        var handler = window.matrixHandler;
        if (!handler || typeof handler.initializeMatrixContainer !== 'function') {
            return Promise.resolve();
        }
        var pending = Array.prototype.slice.call(
            document.querySelectorAll('[data-slice-needs-init]:not([data-slice-init-started])')
        );
        if (!pending.length) return Promise.resolve();
        return Promise.all(pending.map(function (container) {
            if (!container.isConnected) return Promise.resolve();
            // One attempt per slice. Success or failure, it is no longer "restoring".
            container.setAttribute('data-slice-init-started', '1');
            var done = function () { container.removeAttribute('data-slice-needs-init'); };
            try {
                return withTimeout(Promise.resolve(handler.initializeMatrixContainer(container)), INIT_TIMEOUT_MS).then(done, done);
            } catch (error) {
                done();
                return Promise.resolve();
            }
        }));
    }

    // A matrix restore can wait on the network. Do not let a slow one stop the store
    // from following the user's edits.
    function withTimeout(promise, ms) {
        return new Promise(function (resolve) {
            var timer = setTimeout(resolve, ms);
            promise.then(function () { clearTimeout(timer); resolve(); }, function () { clearTimeout(timer); resolve(); });
        });
    }

    function repeatEntriesReady() {
        if (!gateIsYes()) return true;
        var section = document.querySelector('[data-entry-key="activation-list"]');
        if (!section || section.classList.contains('relevance-hidden')) return true;
        return !!section.querySelector('.repeat-entry');
    }

    function sync() {
        if (syncing || !gateBlock()) return;
        if (!repeatEntriesReady()) return;
        syncing = true;
        resync = false;
        var state;
        try {
            state = render();
            // Write the store before row restore. Cells are already painted, and any
            // saved key that is not in the DOM yet stays in the store until restore finishes.
            commit(state);
        } catch (error) {
            syncing = false;
            return;
        }
        var finish = function () {
            try {
                commit(state);
            } finally {
                syncing = false;
                if (resync) schedule();
            }
        };
        initPendingSlices().then(finish, finish);
    }

    var scheduled = false;
    function schedule() {
        if (syncing) {
            resync = true;
            return;
        }
        if (scheduled) return;
        scheduled = true;
        setTimeout(function () {
            scheduled = false;
            sync();
        }, 200);
    }

    function submitAction(event) {
        var submitter = event.submitter;
        if (submitter && submitter.getAttribute('name') === 'action') return submitter.value || '';
        var button = event.target && event.target.closest && event.target.closest('button[type="submit"][name="action"]');
        if (button) return button.value || '';
        var current = document.activeElement;
        if (current && current.getAttribute && current.getAttribute('name') === 'action') return current.value || '';
        return '';
    }

    function guardSubmit(event) {
        if (!gateBlock()) return;
        if (SUBMIT_ACTIONS.indexOf(submitAction(event)) === -1) return;
        var state = render();
        commit(state);
        var message = pageError();
        ensureBanner(message);
        if (!message) return;
        event.preventDefault();
        event.stopPropagation();
    }

    function boot() {
        if (boot.done || !gateBlock()) return;
        boot.done = true;
        sync();
        setTimeout(sync, 500);
        setTimeout(sync, 1500);
        var section = document.querySelector('[data-entry-key="activation-list"]');
        if (section && window.MutationObserver) {
            new MutationObserver(schedule).observe(section, { childList: true, subtree: true });
        }
        document.addEventListener('input', schedule, true);
        document.addEventListener('change', schedule, true);
        document.addEventListener('click', guardSubmit, true);
        document.addEventListener('submit', guardSubmit, true);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
}());
