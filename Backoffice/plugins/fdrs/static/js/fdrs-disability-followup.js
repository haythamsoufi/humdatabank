/**
 * Tuck FDRS disability (_ddd) and Washington Group (_wgq) questions into a
 * footer stripe on the parent indicator, like the CHF readout on funding items.
 * DNA / N/A on the parent hides both questions. Saved answers are kept so they
 * come back when the flag is cleared; they are only wiped when the user checks
 * DNA / N/A in this session.
 */
(function () {
    var STYLES = {
        disability_followup: true,
        washington_group_followup: true,
    };

    function isFollowup(el) {
        return !!(el && el.getAttribute && STYLES[el.getAttribute("data-entry-style")]);
    }

    function isAvailabilityInput(input) {
        var name = (input && input.name) || "";
        return name.endsWith("_data_not_available") || name.endsWith("_not_applicable");
    }

    function parentBlock(followup) {
        var el = followup.previousElementSibling;
        while (el && isFollowup(el)) el = el.previousElementSibling;
        if (el && el.classList.contains("form-item-block")) return el;
        var wrap = followup.parentElement;
        if (!wrap || wrap.classList.contains("form-item-block")) return null;
        el = wrap.previousElementSibling;
        while (el) {
            var block = el.classList.contains("form-item-block")
                ? el
                : el.querySelector && el.querySelector(".form-item-block");
            if (block && isFollowup(block)) {
                el = el.previousElementSibling;
                continue;
            }
            if (block) return block;
            el = el.previousElementSibling;
        }
        return null;
    }

    function ensureStripe(parent) {
        var stripe = parent.querySelector(":scope > .fdrs-disability-stripe");
        if (stripe) return stripe;
        stripe = document.createElement("div");
        stripe.className = "fdrs-disability-stripe layout-ignore";
        parent.appendChild(stripe);
        return stripe;
    }

    function tidyLabel(block) {
        var label = block.querySelector("label");
        if (!label || label.getAttribute("data-fdrs-disability-tidied")) return;
        label.setAttribute("data-fdrs-disability-tidied", "1");
        label.innerHTML = label.innerHTML.replace(/\s*↳\s*/g, " ");
    }

    function availabilityChecked(parent) {
        var inputs = parent.querySelectorAll(
            'input[name$="_data_not_available"], input[name$="_not_applicable"]'
        );
        for (var i = 0; i < inputs.length; i++) {
            if (inputs[i].closest(".fdrs-disability-stripe")) continue;
            if (inputs[i].checked) return true;
        }
        return false;
    }

    function clearFollowups(stripe) {
        stripe.querySelectorAll('input[type="checkbox"], input[type="radio"]').forEach(function (input) {
            if (isAvailabilityInput(input) || !input.checked) return;
            input.checked = false;
            input.dispatchEvent(new Event("change", { bubbles: true }));
        });
    }

    function setStripeHidden(stripe, hide) {
        stripe.hidden = hide;
        if (hide) {
            stripe.setAttribute("data-fdrs-unavailable", "1");
        } else {
            stripe.removeAttribute("hidden");
            stripe.removeAttribute("data-fdrs-unavailable");
            stripe.style.display = "";
        }
    }

    function syncStripe(parent, clearIfHiding) {
        var stripe = parent.querySelector(":scope > .fdrs-disability-stripe");
        if (!stripe) return;
        var hide = availabilityChecked(parent);
        if (hide && clearIfHiding) clearFollowups(stripe);
        setStripeHidden(stripe, hide);
    }

    function attach() {
        document.querySelectorAll(".form-item-block[data-entry-style]").forEach(function (block) {
            if (!isFollowup(block) || block.closest(".fdrs-disability-stripe")) return;
            var parent = parentBlock(block);
            if (!parent) return;
            block.classList.add("layout-ignore");
            var oldParent = block.parentElement;
            ensureStripe(parent).appendChild(block);
            tidyLabel(block);
            syncStripe(parent, false);
            if (
                oldParent &&
                oldParent.getAttribute("data-layout-row") != null &&
                !oldParent.querySelector(".form-item-block")
            ) {
                oldParent.remove();
            }
        });
    }

    function onAvailabilityChange(event) {
        var target = event.target;
        if (!target || target.type !== "checkbox" || !isAvailabilityInput(target)) return;
        if (target.closest(".fdrs-disability-stripe")) return;
        var parent = target.closest(".form-item-block");
        if (parent) syncStripe(parent, true);
    }

    function start() {
        attach();
        document.addEventListener("change", onAvailabilityChange, true);
        window.setTimeout(attach, 600);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
