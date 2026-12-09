(function () {
    'use strict';
    var forms = document.querySelectorAll('[data-dref-demo-form]');
    Array.prototype.forEach.call(forms, function (form) {
        var button = form.querySelector('[data-dref-demo-start]');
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
    });
})();
