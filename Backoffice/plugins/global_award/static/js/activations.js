/* Repeats each cross-cutting indicator when the National Society lists activations. */
(function () {
    var SUM_TOLERANCE = 0.02;
    var SUBMIT_ACTIONS = ['submit', 'send_for_review', 'submit_page'];
    var NON_ACTIVATION = 'Non-activation related activities';
    var LIST_MESSAGE = 'List each activation. Every cross-cutting indicator is then entered for each one.';
    var SUM_MESSAGE = 'Non-activation and the activation figures must add up to the overall.';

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
        if (addLabel && addLabel.textContent !== 'Add activation') {
            addLabel.textContent = 'Add activation';
        }
    }

    function readActivations() {
        var section = document.querySelector('[data-entry-key="activation-list"]');
        if (!section || section.classList.contains('relevance-hidden')) {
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
        // The repeat UI keeps the field the user types in, and a hidden copy inside
        // the entry. Both share a name. Keep them equal, then read one name per entry.
        var groups = {};
        Array.prototype.forEach.call(section.querySelectorAll('input[type="text"], textarea'), function (el) {
            if (!el.name || el.name.indexOf('repeat_') !== 0) return;
            (groups[el.name] = groups[el.name] || []).push(el);
        });
        return Object.keys(groups).map(function (name) {
            var inputs = groups[name];
            var visible = inputs.filter(function (el) { return el.offsetParent !== null; })[0];
            var source = visible || inputs[0];
            inputs.forEach(function (el) { if (el !== source) el.value = source.value; });
            var match = name.match(/^repeat_\d+_(\d+)_/);
            return { id: match ? match[1] : name, name: (source.value || '').trim() };
        }).filter(function (row) { return row.name; });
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

    function cellMap(value) {
        var found = {};
        if (value && typeof value === 'object' && !Array.isArray(value)) {
            Object.keys(value).forEach(function (key) {
                if (!key || key.charAt(0) === '_') return;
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

    function gapsFor(overall, parts) {
        var overallCells = cellMap(overall);
        var partMaps = parts.map(cellMap);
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

    function retargetClone(clone, originalId, newId, saved) {
        clone.setAttribute('data-slice-clone', '1');
        if (clone.classList.contains('matrix-container')) {
            Array.prototype.forEach.call(clone.querySelectorAll('[id]'), function (el) {
                if (el.id && el.id.indexOf(String(originalId)) !== -1) {
                    el.id = el.id.split(String(originalId)).join(newId);
                }
            });
            clone.dataset.fieldId = newId;
            var hidden = clone.querySelector('input[type="hidden"]');
            if (hidden) {
                hidden.removeAttribute('name');
                hidden.value = JSON.stringify(saved && typeof saved === 'object' ? saved : {});
            }
            Array.prototype.forEach.call(clone.querySelectorAll('input'), function (input) {
                if (input.type === 'hidden') return;
                if (input.type === 'checkbox') input.checked = false;
                else input.value = '';
            });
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
        title.textContent = row.id === 'non_activation' ? NON_ACTIVATION : row.name;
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
            overall.textContent = 'Overall';
            control.parentNode.insertBefore(overall, control);
        }
        var wanted = [{ id: 'non_activation', name: NON_ACTIVATION }].concat(activations);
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
                if (heading) heading.textContent = row.id === 'non_activation' ? NON_ACTIVATION : row.name;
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

    function writeStore(activations) {
        var input = storeInput();
        if (!input || !gateIsYes()) return;
        var fields = {};
        document.querySelectorAll('[data-entry-style="activation_split"], [data-entry-style="activation_split_repeat"]').forEach(function (block) {
            if (block.closest('.relevance-hidden')) return;
            var itemId = block.getAttribute('data-item-id');
            var control = originalControl(block);
            if (!itemId || !control) return;
            var activationsData = {};
            Array.prototype.forEach.call(block.querySelectorAll('.ga-activation-slice'), function (slice) {
                if (slice.dataset.slice === 'non_activation') return;
                activationsData[slice.dataset.slice] = readSliceValue(slice);
            });
            fields[itemId] = {
                non_activation: readSliceValue(block.querySelector('[data-slice="non_activation"]')),
                activations: activationsData
            };
        });
        input.value = JSON.stringify({ names: activations, fields: fields });
    }

    function markSums() {
        document.querySelectorAll('[data-entry-style="activation_split"]').forEach(function (block) {
            if (block.closest('.relevance-hidden') || !block.querySelector('.ga-activation-slice')) {
                var stale = block.querySelector('.ga-activation-error');
                if (stale) stale.remove();
                return;
            }
            var control = originalControl(block);
            var parts = [readSliceValue(block.querySelector('[data-slice="non_activation"]'))];
            Array.prototype.forEach.call(block.querySelectorAll('.ga-activation-slice'), function (slice) {
                if (slice.dataset.slice !== 'non_activation') parts.push(readSliceValue(slice));
            });
            var gaps = gapsFor(readControl(control), parts);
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
            error.textContent = SUM_MESSAGE;
        });
    }

    function pageError() {
        if (!gateIsYes()) return '';
        if (!readActivations().length) return LIST_MESSAGE;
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

    function sync() {
        if (syncing || !gateBlock()) return;
        syncing = true;
        try {
            var active = gateIsYes();
            var activations = active ? readActivations() : null;
            var store = readStore();
            var changed = false;
            document.querySelectorAll('[data-entry-style="activation_split"], [data-entry-style="activation_split_repeat"]').forEach(function (block) {
                if (block.closest('.relevance-hidden')) {
                    layout(block, null, store);
                    return;
                }
                if (layout(block, activations, store)) changed = true;
            });
            if (changed && window.matrixHandler && typeof window.matrixHandler.initializeMatrices === 'function') {
                window.matrixHandler.initializeMatrices();
            }
            writeStore(activations || []);
            markSums();
        } finally {
            syncing = false;
        }
    }

    var scheduled = false;
    function schedule() {
        if (scheduled) return;
        scheduled = true;
        setTimeout(function () {
            scheduled = false;
            sync();
        }, 200);
    }

    function boot() {
        if (!gateBlock()) return;
        sync();
        setTimeout(sync, 500);
        setTimeout(sync, 1500);
        var section = document.querySelector('[data-entry-key="activation-list"]');
        if (section && window.MutationObserver) {
            new MutationObserver(schedule).observe(section, { childList: true, subtree: true });
        }
        document.addEventListener('input', schedule, true);
        document.addEventListener('change', schedule, true);
        document.addEventListener('click', function (event) {
            var button = event.target.closest && event.target.closest('button[type="submit"][name="action"]');
            // Only a submit is checked; save and save_page are drafts.
            if (!button || SUBMIT_ACTIONS.indexOf(button.value) === -1 || !gateBlock()) return;
            sync();
            var message = pageError();
            ensureBanner(message);
            if (!message) return;
            event.preventDefault();
            event.stopPropagation();
        }, true);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
}());
