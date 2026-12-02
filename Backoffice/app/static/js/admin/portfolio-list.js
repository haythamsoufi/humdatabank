/* Projects tab of a programme page: changing a filter reloads the list. */
(function () {
    var form = document.getElementById('portfolio-filters');
    if (!form) return;
    form.addEventListener('change', function () {
        form.submit();
    });
})();
