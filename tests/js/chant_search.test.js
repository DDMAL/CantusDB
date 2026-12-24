"use strict";

// The chant search form is restored from the URL after each search. The server
// trims the dropdown values and the search bar (#2005), so the form must restore
// the trimmed values too.

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const source = fs.readFileSync(
    path.join(__dirname, "../../django/cantusdb_project/static/js/chant_search.js"),
    "utf8",
);

// Like a browser <select>, a value that isn't one of the options leaves it blank.
function select(options) {
    let value = options[0];
    return {
        get value() {
            return value;
        },
        set value(next) {
            value = options.includes(next) ? next : "";
        },
    };
}

function load(search) {
    const elements = {
        opFilter: select(["starts_with", "contains", "ends_with"]),
        indexingNotesOp: select(["contains", "starts_with"]),
        serviceFilter: select([""]),
        genreFilter: select([""]),
        melodiesFilter: select([""]),
        keywordSearch: { value: "" },
        cantus_id: { value: "" },
    };
    let onLoad;
    const context = {
        URLSearchParams,
        document: { getElementById: id => elements[id] || null },
        window: {
            location: { search },
            addEventListener: (type, callback) => {
                if (type === "load") onLoad = callback;
            },
        },
    };
    vm.runInNewContext(source, context);
    onLoad();
    return elements;
}

test("a padded operator keeps its option selected", () => {
    const { opFilter } = load("?keyword=Alleluia&op=+ends_with+");
    assert.equal(opFilter.value, "ends_with");
});

test("a padded indexing notes operator keeps its option selected", () => {
    const { indexingNotesOp } = load("?indexing_notes=ams&indexing_notes_op=+starts_with");
    assert.equal(indexingNotesOp.value, "starts_with");
});

test("a padded search bar term fills the keyword without spaces", () => {
    const { keywordSearch, opFilter } = load("?search_bar=+Alleluia+");
    assert.equal(keywordSearch.value, "Alleluia");
    assert.equal(opFilter.value, "starts_with");
});
