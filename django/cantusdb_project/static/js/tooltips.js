// Turn elements with data-bs-toggle="tooltip" into Bootstrap tooltips, which
// show straight away instead of after the browser's delay for title text.
document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll('[data-bs-toggle="tooltip"]').forEach(function (element) {
        bootstrap.Tooltip.getOrCreateInstance(element);
    });
});
