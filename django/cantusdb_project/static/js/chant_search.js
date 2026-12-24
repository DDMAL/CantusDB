function containsNoNumerals(str) {
    return /^\D*$/.test(str);
  }

window.addEventListener("load", function () {
    // Make sure the select components keep their values across multiple GET requests
    // so the user can "drill down" on what they want
    const opFilter = document.getElementById("opFilter");
    const serviceFilter = document.getElementById("serviceFilter");
    const genreFilter = document.getElementById("genreFilter");
    const functionFilter = document.getElementById("functionFilter");
    const segmentFilter = document.getElementById("segmentFilter");
    const melodiesFilter = document.getElementById("melodiesFilter");
    const keywordField = document.getElementById("keywordSearch");
    const cantusIDField = document.getElementById("cantus_id");
    const indexingNotesOp = document.getElementById("indexingNotesOp");

    // The server trims the dropdown values and the search bar (#2005), so
    // restore the trimmed values too: a padded "op" matches no option, and the
    // next Apply would drop it. (The keyword boxes are filled by the template.)
    const urlParams = new URLSearchParams();
    new URLSearchParams(window.location.search).forEach((value, key) => {
        urlParams.append(key, value.trim());
    });
    if (urlParams.has("op")) {
        opFilter.value = urlParams.get("op");
    }
    if (urlParams.has("service")) {
        serviceFilter.value = urlParams.get("service");
    }
    if (urlParams.has("genre")) {
        genreFilter.value = urlParams.get("genre");
    }
    if (functionFilter && urlParams.has("liturgical_function")) {
        functionFilter.value = urlParams.get("liturgical_function");
    }
    if (segmentFilter && urlParams.has("segment")) {
        segmentFilter.value = urlParams.get("segment");
    }
    if (urlParams.has("melodies")) {
        melodiesFilter.value = urlParams.get("melodies");
    }
    if (urlParams.has("indexing_notes_op")) {
        indexingNotesOp.value = urlParams.get("indexing_notes_op")
    }
    if (urlParams.has("search_bar")) {
        let search_term = urlParams.get("search_bar");
        if (containsNoNumerals(search_term)) {
            // assume user is doing an incipit search
            opFilter.value = "starts_with"
            keywordField.value = search_term
        } else {
            // if search term contains other characters, assume user
            // is doing a Cantus ID search
            cantusIDField.value = search_term
        }
    }
});
