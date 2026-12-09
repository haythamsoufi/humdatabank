(function () {
    'use strict';
    var form = document.getElementById('dref-demo-seed-form');
    if (!form) {
        return;
    }
    var button = document.getElementById('dref-demo-seed-start');
    form.addEventListener('submit', function (event) {
        var message = form.getAttribute('data-confirm') || '';
        if (message && !window.confirm(message)) {
            event.preventDefault();
            return;
        }
        // The seed runs in the request. Stop a second click from starting it twice.
        if (button) {
            window.setTimeout(function () {
                button.disabled = true;
            }, 0);
        }
    });
})();
