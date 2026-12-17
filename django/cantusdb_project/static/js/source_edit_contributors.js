// "+ Add" on a suggested person (see source_contributor_suggestions.html):
// select them in the field's autocomplete, then drop the suggestion.
function addSuggestedContributor(button) {
    const suggestions = button.closest(".contributor-suggestions");
    const select = document.getElementById(suggestions.dataset.field);
    const userId = button.dataset.userId;
    let option = Array.from(select.options).find((o) => o.value === userId);
    if (!option) {
        option = new Option(button.dataset.userName, userId);
        select.appendChild(option);
    }
    option.selected = true;
    // The autocomplete widget redraws its chosen names on "change".
    select.dispatchEvent(new Event("change", { bubbles: true }));
    button.closest(".contributor-suggestion").remove();
    if (!suggestions.querySelector(".contributor-suggestion")) {
        suggestions.remove();
    }
}
