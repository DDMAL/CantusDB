const NOTE_IMAGE_DIR = "/static/melody search tool/";
// The staff has this many note slots (the <img id="1"> … <img id="14"> tags).
const MAX_NOTES = 14;
// Typing in a filter box waits this long for a pause before searching, so a
// word is one search rather than one per letter.
const TYPING_DELAY_MS = 300;

// The staff's pitch bands from top to bottom: a point less than `below` pixels
// from the top of the staff, and in no band above, is that band's Volpiano
// `note`, drawn with `image`. The last band runs to the bottom of the staff.
const STAFF_PITCHES = [
    { below: 22, note: "q", image: "b2" },
    { below: 30, note: "p", image: "a2" },
    { below: 37, note: "o", image: "g1" },
    { below: 45, note: "n", image: "f1" },
    { below: 52, note: "m", image: "e1" },
    { below: 60, note: "l", image: "d1" },
    { below: 67, note: "k", image: "c1" },
    { below: 75, note: "j", image: "b1" },
    { below: 82, note: "h", image: "a1" },
    { below: 90, note: "g", image: "g" },
    { below: 97, note: "f", image: "f" },
    { below: 105, note: "e", image: "e" },
    { below: 112, note: "d", image: "d" },
    { below: 120, note: "c", image: "c" },
    { below: 127, note: "b", image: "b" },
    { below: 135, note: "a", image: "a" },
    { below: Infinity, note: "9", image: "9" },
];
const EMPTY_SLOT = NOTE_IMAGE_DIR + "-.jpg";

function noteImage(pitch) {
    return NOTE_IMAGE_DIR + pitch.image + ".jpg";
}

function melodySearch() {
    // `index` is the index of the currently active note slot, it starts from one
    var index = 1;
    // `notes` is a string consisting of all notes put on the canvas
    var notes = "";
    // `anywhere` is true when "search anywhere" is checked,
    // false when "search beginning" is checked
    var anywhere = false;
    // `transpose` is true when "exact matches + transpositions" is checked,
    // false when "exact matches" is checked
    var transpose = false;
    // `searchInSource` differentiates between searching in a specific source or searching across all sources
    var searchInSource = false;
    // the filter boxes' pending search, while the user is still typing
    var typingTimer = null;

    // lastXhttp is a pointer to the last ajax request
    // if the user clicks on the canvas or deletes notes very fast, the older requests
    // may not finish before the newer ones, causing the result table being updated multiple times,
    // potentially with wrong results from the older requests
    // therefore we keep a pointer to the last request and abort it whenever sending a new request
    var lastXhttp = new XMLHttpRequest();
    const drawArea = document.getElementById("drawArea");
    const deleteOneButton = document.getElementById("deleteOne");
    const deleteAllButton = document.getElementById("deleteAll");
    const searchBeginButton = document.getElementById("searchBegin");
    const searchAnywhereButton = document.getElementById("searchAnywhere");
    const searchExactButton = document.getElementById("searchExact");
    const searchTransposeButton = document.getElementById("searchTranspose");
    const siglumField = document.getElementById("siglum");
    const textSearchField = document.getElementById("textSearch");
    const genreField = document.getElementById("genre");
    const feastField = document.getElementById("feast");
    const modeField = document.getElementById("mode");
    const resultsDiv = document.getElementById("resultsDiv");
    const searchingPrompt = document.getElementById("searchingPrompt");

    // Fetch every note image once up front, so the first hover over each
    // pitch does not wait for its image (#1133).
    for (const pitch of STAFF_PITCHES) {
        new Image().src = noteImage(pitch);
    }

    // if put this EventListener on drawArea only, the note will 'stick' to the bottom row if the mouse move too fast vertically
    drawArea.parentElement.addEventListener("mousemove", trackMouse);
    drawArea.addEventListener("click", trackClick);
    deleteOneButton.addEventListener("click", deleteOneNote);
    deleteAllButton.addEventListener("click", deleteAllNotes);
    searchBeginButton.addEventListener("click", () => setOptions({ anywhere: false }));
    searchAnywhereButton.addEventListener("click", () => setOptions({ anywhere: true }));
    searchExactButton.addEventListener("click", () => setOptions({ transpose: false }));
    searchTransposeButton.addEventListener("click", () => setOptions({ transpose: true }));
    // for the search fields, search once the user pauses typing
    for (const field of [siglumField, textSearchField, genreField, feastField, modeField]) {
        field.addEventListener("input", searchAfterTyping);
    }

    // check the page url for the `source` param, which indicates searching in a specific source
    const urlParams = new URLSearchParams(window.location.search);
    // if searching in a specific source, make the siglum field read-only
    if (urlParams.has("source")) {
        searchInSource = true;
        siglumField.readOnly = true;
    }

    // The pitch at a mouse position, or null outside the staff. The staff is
    // measured at every event rather than once at page load, so the pitches
    // stay right when the page above it changes height (#2013).
    function pitchAt(event) {
        const staff = drawArea.getBoundingClientRect();
        const x = event.clientX;
        const y = event.clientY - staff.top;
        if (x < staff.left || x > staff.right || y < 0 || y >= staff.bottom - staff.top) {
            return null;
        }
        return STAFF_PITCHES.find(pitch => y < pitch.below);
    }

    function slot(slotIndex) {
        return document.getElementById(String(slotIndex));
    }

    function showInSlot(slotIndex, src) {
        const image = slot(slotIndex);
        // Only swap the image when the pitch changes, not on every mouse move.
        if (image && !image.src.endsWith(encodeURI(src)) && !image.src.endsWith(src)) {
            image.src = src;
        }
    }

    // Keep the slot that takes the next note in view when a narrow window
    // scrolls the staff, so no note is ever entered out of sight (#1173).
    // Only the staff scrolls, sideways; the page itself does not move.
    function revealSlot(slotIndex) {
        const image = slot(slotIndex);
        if (!image) {
            return;
        }
        const staff = drawArea.getBoundingClientRect();
        const box = image.getBoundingClientRect();
        if (box.right > staff.right) {
            drawArea.scrollLeft += box.right - staff.right;
        } else if (box.left < staff.left) {
            drawArea.scrollLeft -= staff.left - box.left;
        }
    }

    function trackClick(event) {
        if (index > MAX_NOTES) {
            return;
        }
        const pitch = pitchAt(event);
        // The same pitch twice in a row is one note in the search, so it is not added.
        if (!pitch || pitch.note === notes.slice(-1)) {
            return;
        }
        notes += pitch.note;
        showInSlot(index, noteImage(pitch));
        // move focus to the next slot
        index = index + 1;
        revealSlot(index);
        search();
    }

    function trackMouse(event) {
        // preview the pitch under the mouse in the next free slot
        const pitch = pitchAt(event);
        showInSlot(index, pitch ? noteImage(pitch) : EMPTY_SLOT);
    }

    function searchAfterTyping() {
        clearTimeout(typingTimer);
        typingTimer = setTimeout(() => search(), TYPING_DELAY_MS);
    }

    function setOptions(options) {
        const changed = Object.keys(options).some(key =>
            (key === "anywhere" ? anywhere : transpose) !== options[key]);
        if (!changed) {
            return;
        }
        if ("anywhere" in options) anywhere = options.anywhere;
        if ("transpose" in options) transpose = options.transpose;
        search();
    }

    // Stop whatever search is waiting or running, so it cannot fill the results.
    function cancelSearch() {
        clearTimeout(typingTimer);
        typingTimer = null;
        lastXhttp.abort();
        searchingPrompt.style.display = "none";
        resultsDiv.removeAttribute("aria-busy");
    }

    // make an ajax call to the Django backend: do the search and return results
    function search(page = 1) {
        // if there's no notes, don't search
        // this happens when the user fills in the search fields but doesn't input melody
        if (notes === "") {
            return;
        }
        // A filter typed but not yet searched makes the page on screen out of
        // date, so the new search starts again at page 1.
        if (typingTimer !== null) {
            page = 1;
        }
        cancelSearch();
        // A single note has no interval to transpose: it would match every
        // melody in the database (#802).
        if (transpose && notes.length < 2) {
            resultsDiv.textContent = "";
            resultsDiv.appendChild(element("p", { className: "mt-3",
                text: "Add a second note to search with transpositions." }));
            return;
        }
        const xhttp = new XMLHttpRequest();
        // construct the ajax url with search parameters
        const url = new URL("/ajax/melody-search/", window.location.origin);
        url.searchParams.append("notes", notes);
        url.searchParams.append("anywhere", anywhere);
        url.searchParams.append("transpose", transpose);
        url.searchParams.append("siglum", siglumField.value);
        url.searchParams.append("text", textSearchField.value);
        url.searchParams.append("genre", genreField.value);
        url.searchParams.append("feast", feastField.value);
        url.searchParams.append("mode", modeField.value);
        url.searchParams.append("page", page);
        // if searching in a specific source, pass the source id as a search param
        if (searchInSource) {
            url.searchParams.append("source", urlParams.get("source"));
        }

        xhttp.open("GET", url);
        xhttp.onload = function () {
            if (this !== lastXhttp) {
                return;
            }
            searchingPrompt.style.display = "none";
            resultsDiv.removeAttribute("aria-busy");
            if (this.status === 429) {
                showSearchError("Search is busy. Please wait a few seconds, then try again.", page);
                return;
            }
            if (this.status < 200 || this.status >= 300) {
                showSearchError("The search could not finish. Please try again.", page);
                return;
            }
            let data;
            try {
                data = JSON.parse(this.response);
            } catch {
                showSearchError("The search could not finish. Please try again.", page);
                return;
            }
            if (!isValidResponse(data)) {
                showSearchError("The search could not finish. Please try again.", page);
                return;
            }
            showResults(data);
            // after moving to another page, bring its first result into view
            if (page !== 1 && resultsDiv.scrollIntoView) {
                resultsDiv.scrollIntoView({ block: "start" });
            }
        }
        xhttp.onerror = function () {
            if (this === lastXhttp) {
                searchingPrompt.style.display = "none";
                resultsDiv.removeAttribute("aria-busy");
                showSearchError("The search could not finish. Check your connection and try again.", page);
            }
        }
        xhttp.send();
        // update the pointer to the last xhttp request
        lastXhttp = xhttp;
        // show that the results below are being replaced
        searchingPrompt.style.display = "inline";
        resultsDiv.setAttribute("aria-busy", "true");
    }

    function isValidResponse(data) {
        const optionalCount = value => value === undefined || (Number.isInteger(value) && value >= 1);
        return (
            data !== null &&
            typeof data === "object" &&
            Number.isInteger(data.result_count) &&
            data.result_count >= 0 &&
            Array.isArray(data.results) &&
            !data.results.some(chant => chant === null || typeof chant !== "object") &&
            optionalCount(data.page) &&
            optionalCount(data.page_count)
        );
    }

    function showResults(data) {
        const page = data.page || 1;
        const pageCount = data.page_count || 1;
        resultsDiv.textContent = "";

        const heading = element("p", { className: "mt-3 mb-2" });
        const count = data.result_count === 1 ? "1 melody" : `${data.result_count} melodies`;
        heading.appendChild(document.createTextNode("Search results "));
        heading.appendChild(element("b", { text: `(${count})` }));
        if (pageCount > 1 && data.results.length > 0 && Number.isInteger(data.page_size)) {
            const first = (page - 1) * data.page_size + 1;
            const last = first + data.results.length - 1;
            heading.appendChild(document.createTextNode(` — showing ${first}–${last}`));
        }
        resultsDiv.appendChild(heading);
        if (data.results.length === 0) {
            return;
        }

        const table = element("table", { className: "table table-bordered table-sm small" });
        table.style.tableLayout = "fixed";
        table.style.width = "100%";
        const body = element("tbody");
        for (const chant of data.results) {
            body.appendChild(resultRow(chant));
        }
        table.appendChild(body);
        resultsDiv.appendChild(table);

        if (pageCount > 1) {
            resultsDiv.appendChild(pager(page, pageCount));
        }
    }

    // Values go in as text, never as HTML: incipits and feasts are typed in by
    // contributors.
    function resultRow(chant) {
        const row = element("tr");

        const where = element("td");
        where.style.width = "20%";
        where.appendChild(element("b", { text: chant.computed_siglum }));
        where.appendChild(element("br"));
        where.appendChild(document.createTextNode("fol. "));
        where.appendChild(element("b", { text: chant.folio }));
        where.appendChild(element("br"));
        where.appendChild(element("b", { text: chant.genre__name }));
        where.appendChild(document.createTextNode(" | Mode: "));
        where.appendChild(element("b", { text: chant.mode }));
        row.appendChild(where);

        const melody = element("td");
        melody.style.width = "80%";
        const link = element("a", { href: chant.chant_link });
        link.target = "_blank";
        link.appendChild(element("b", { text: chant.incipit }));
        melody.appendChild(link);
        melody.appendChild(element("br"));
        // pb-2 = bottom padding, so that the lower notes in volpiano do not get cut off
        const volpiano = element("div", { className: "pb-2", text: chant.volpiano });
        Object.assign(volpiano.style, {
            fontFamily: "volpiano", fontSize: "28px", whiteSpace: "nowrap",
            overflow: "hidden", textOverflow: "clip",
        });
        melody.appendChild(volpiano);
        const feast = element("div", { text: chant.feast__name });
        feast.style.float = "right";
        melody.appendChild(feast);
        row.appendChild(melody);
        return row;
    }

    function pager(page, pageCount) {
        const nav = element("nav", { className: "d-flex align-items-center mb-3" });
        nav.setAttribute("aria-label", "Melody search result pages");
        const previous = pageButton("Previous", page - 1, page <= 1);
        const next = pageButton("Next", page + 1, page >= pageCount);
        nav.appendChild(previous);
        nav.appendChild(element("span", { className: "mx-3", text: `Page ${page} of ${pageCount}` }));
        nav.appendChild(next);
        return nav;
    }

    function pageButton(label, page, disabled) {
        const button = element("button", { className: "btn btn-sm btn-outline-dark", text: label });
        button.type = "button";
        button.disabled = disabled;
        button.addEventListener("click", () => search(page));
        return button;
    }

    function element(tag, { className, text, href } = {}) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (href) node.href = href;
        // null and undefined show as nothing, never as "null"
        if (text !== undefined) node.textContent = text == null ? "" : String(text);
        return node;
    }

    function showSearchError(message, page) {
        searchingPrompt.style.display = "none";
        resultsDiv.textContent = "";
        const warning = document.createElement("div");
        warning.className = "alert alert-warning mt-3";
        warning.role = "alert";
        warning.textContent = message + " ";
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "btn btn-secondary btn-sm";
        retry.textContent = "Try again";
        retry.addEventListener("click", () => search(page));
        warning.appendChild(retry);
        resultsDiv.appendChild(warning);
    }

    function clearResults() {
        cancelSearch();
        resultsDiv.textContent = "";
    }

    function deleteOneNote() {
        if (notes === "") {
            return;
        }
        // set the focused slot back one unit
        index = index - 1;
        showInSlot(index, EMPTY_SLOT);
        revealSlot(index);
        // remove the last character from the search term
        notes = notes.slice(0, -1);
        // redo the search using updated notes
        if (notes !== "") {
            search();
        } else {
            clearResults();
        }
    }

    function deleteAllNotes() {
        for (let i = 1; i <= MAX_NOTES; i++) {
            showInSlot(i, EMPTY_SLOT);
        }
        // set the focused slot to the beginning, with the clef back in view
        index = 1;
        drawArea.scrollLeft = 0;
        // set the search term to empty
        notes = "";
        clearResults();
    }
}

window.addEventListener("load", melodySearch);
