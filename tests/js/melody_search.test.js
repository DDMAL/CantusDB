"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const source = fs.readFileSync(path.join(__dirname, "../../django/cantusdb_project/static/js/melody_search.js"), "utf8");

function element(tag = "div") {
    let content = "";
    const attrs = {};
    return {
        tagName: tag.toUpperCase(), value: "", src: "", style: {}, children: [], listeners: {},
        parentElement: { addEventListener() {} },
        get innerHTML() { return content; },
        set innerHTML(value) { content = value; this.children = []; },
        get textContent() { return content + this.children.map(child => child.textContent).join(""); },
        set textContent(value) { content = value; this.children = []; },
        getBoundingClientRect() { return { left: 0, right: 500, top: 0, bottom: 150 }; },
        addEventListener(type, callback) { this.listeners[type] = callback; },
        fire(type, event = {}) { this.listeners[type]?.(event); },
        appendChild(child) { this.children.push(child); },
        setAttribute(name, value) { attrs[name] = value; },
        removeAttribute(name) { delete attrs[name]; },
        getAttribute(name) { return name in attrs ? attrs[name] : null; },
    };
}

function harness({ search = "?source=17" } = {}) {
    const ids = new Map();
    const byId = id => {
        if (!ids.has(id)) ids.set(id, element());
        return ids.get(id);
    };
    const drawArea = byId("drawArea");
    // where the staff's parent forwards mouse moves
    drawArea.parentElement = element();
    const requests = [];
    const timers = [];
    const preloaded = [];
    const context = {
        window: {
            addEventListener(type, callback) { if (type === "load") callback(); },
            location: { origin: "http://localhost", search },
        },
        document: {
            getElementById: byId, body: element(), createElement: element,
            createTextNode: text => ({ textContent: text }),
        },
        URL, URLSearchParams,
        Image: class { set src(value) { preloaded.push(value); } },
        XMLHttpRequest: class {
            open(_method, url) { this.url = url; }
            send() { requests.push(this); }
            abort() { this.aborted = true; }
            respond(status, response) { this.status = status; this.response = response; this.onload(); }
        },
        setTimeout(callback, delay) { const timer = { callback, delay }; timers.push(timer); return timer; },
        clearTimeout(timer) { const at = timers.indexOf(timer); if (at >= 0) timers.splice(at, 1); },
    };
    vm.runInNewContext(source, context);
    const h = {
        byId, requests, timers, preloaded, drawArea,
        note: (clientY, clientX = 10) => drawArea.fire("click", { clientY, clientX }),
        hover: (clientY, clientX = 10) => drawArea.parentElement.fire("mousemove", { clientY, clientX }),
        type: (id, value) => { byId(id).value = value; byId(id).fire("input"); },
        runTimers() { while (timers.length) timers.shift().callback(); },
        get prompt() { return byId("searchingPrompt").style.display; },
        get result() { return byId("resultsDiv"); },
        get table() { return h.result.children.find(child => child.tagName === "TABLE"); },
        get rows() { return h.table ? h.table.children[0].children : []; },
        get pager() { return h.result.children.find(child => child.tagName === "NAV"); },
        get notes() { return h.requests.at(-1).url.searchParams.get("notes"); },
    };
    return h;
}

function chant(overrides = {}) {
    return {
        computed_siglum: "CD", folio: "1r", genre__name: "Antiphon", mode: "1",
        chant_link: "/chant/123/", incipit: "Alleluia", volpiano: "1---g-f---4", feast__name: "Test",
        ...overrides,
    };
}

function page(results, { count = results.length, number = 1, pages = 1, size = 50 } = {}) {
    return JSON.stringify({ results, result_count: count, page: number, page_count: pages, page_size: size });
}

test("a busy melody search shows a message, stops loading and retries only on a click", () => {
    const h = harness();
    h.note(85);
    assert.equal(h.prompt, "inline");
    assert.equal(h.result.getAttribute("aria-busy"), "true");
    h.requests[0].respond(429, "Search is busy.\n");
    assert.match(h.result.textContent, /Search is busy/);
    assert.equal(h.prompt, "none");
    assert.equal(h.result.getAttribute("aria-busy"), null);
    assert.equal(h.requests.length, 1);
    assert.equal(h.timers.length, 0, "a busy search must not retry by itself");
    const retry = h.result.children[0].children[0];
    assert.equal(retry.textContent, "Try again");
    retry.fire("click");
    assert.equal(h.requests.length, 2);
    assert.equal(h.requests[1].url.href, h.requests[0].url.href);
    assert.equal(h.requests[1].url.searchParams.get("source"), "17");
    h.requests[1].respond(200, '{"result_count":0,"results":[]}');
    assert.equal(h.result.textContent, "Search results (0 melodies)");
    assert.equal(h.table, undefined);
    assert.equal(h.prompt, "none");
});

test("server, malformed and network responses stop loading and offer a manual retry", () => {
    for (const failure of ["server", "json", "network"]) {
        const h = harness();
        h.note(85);
        if (failure === "server") h.requests[0].respond(504, "<html>Gateway timeout</html>");
        if (failure === "json") h.requests[0].respond(200, "<html>Unexpected response</html>");
        if (failure === "network") h.requests[0].onerror();
        assert.match(h.result.textContent, /could not finish/);
        assert.equal(h.prompt, "none");
        assert.equal(h.result.getAttribute("aria-busy"), null);
        assert.equal(h.result.children[0].children[0].textContent, "Try again");
        assert.equal(h.requests.length, 1);
        assert.equal(h.timers.length, 0);
    }
});

for (const [name, response] of [
    ["null", "null"],
    ["array", "[]"],
    ["string", '"unexpected"'],
    ["boolean", "true"],
    ["number", "17"],
    ["empty object", "{}"],
    ["missing count", '{"results":[]}'],
    ["missing results", '{"result_count":0}'],
    ["null count", '{"result_count":null,"results":[]}'],
    ["string count", '{"result_count":"0","results":[]}'],
    ["negative count", '{"result_count":-1,"results":[]}'],
    ["fractional count", '{"result_count":0.5,"results":[]}'],
    ["infinite count", '{"result_count":1e309,"results":[]}'],
    ["null results", '{"result_count":0,"results":null}'],
    ["object results", '{"result_count":0,"results":{}}'],
    ["string results", '{"result_count":0,"results":""}'],
    ["null result entry", '{"result_count":1,"results":[null]}'],
    ["string result entry", '{"result_count":1,"results":["Alleluia"]}'],
    ["null after a valid result", JSON.stringify({ result_count: 2, results: [chant(), null] })],
    ["page zero", '{"result_count":0,"results":[],"page":0,"page_count":1}'],
    ["string page count", '{"result_count":0,"results":[],"page":1,"page_count":"2"}'],
]) {
    test(`a successful response with ${name} shows a warning and can be retried`, () => {
        const h = harness();
        h.note(85);
        h.requests[0].respond(200, response);
        assert.match(h.result.textContent, /could not finish/);
        assert.equal(h.prompt, "none");
        assert.equal(h.table, undefined);
        assert.equal(h.requests.length, 1);
        const warning = h.result.children[0];
        assert.match(warning.className, /\balert-warning\b/);
        assert.equal(warning.role, "alert");
        const retry = warning.children[0];
        assert.equal(retry.textContent, "Try again");
        retry.fire("click");
        assert.equal(h.requests.length, 2);
        assert.equal(h.requests[1].url.href, h.requests[0].url.href);
        h.requests[1].respond(200, '{"result_count":0,"results":[]}');
        assert.equal(h.result.textContent, "Search results (0 melodies)");
        assert.equal(h.prompt, "none");
    });
}

test("new notes immediately abort the old request and keep the newest search in control", () => {
    const h = harness();
    h.note(85);
    h.note(95);
    assert.equal(h.requests[0].aborted, true);
    assert.equal(h.requests.length, 2);
    assert.equal(h.requests[1].url.searchParams.get("notes"), "gf");
    h.requests[0].respond(429, "Search is busy");
    h.requests[0].onerror();
    assert.equal(h.result.textContent, "");
    assert.equal(h.prompt, "inline");
    h.requests[1].respond(200, page([chant()]));
    assert.match(h.result.textContent, /\(1 melody\)/);
    assert.match(h.rows[0].textContent, /Alleluia/);
    assert.equal(h.prompt, "none");
});

test("clearing the melody aborts the search and removes its results or retry button", () => {
    const h = harness();
    h.note(85);
    h.byId("deleteAll").fire("click");
    assert.equal(h.requests[0].aborted, true);
    assert.equal(h.result.textContent, "");
    assert.equal(h.prompt, "none");
    h.type("textSearch", "alle");
    h.runTimers();
    assert.equal(h.requests.length, 1, "no melody, no search");
    h.note(85);
    h.requests[1].respond(429, "Search is busy");
    h.byId("deleteOne").fire("click");
    assert.equal(h.result.textContent, "");
    assert.equal(h.result.children.length, 0);
});

test("each band of the staff enters its own pitch, measured from the top of the staff", () => {
    const expected = [[5, "q"], [25, "p"], [33, "o"], [40, "n"], [50, "m"], [55, "l"], [65, "k"], [70, "j"],
        [80, "h"], [85, "g"], [95, "f"], [100, "e"], [110, "d"], [115, "c"], [125, "b"], [130, "a"], [149, "9"]];
    for (const [y, note] of expected) {
        const h = harness();
        h.note(y);
        assert.equal(h.notes, note, `y=${y}`);
        assert.equal(h.byId("1").src, `/static/melody search tool/${{ q: "b2", p: "a2", o: "g1", n: "f1",
            m: "e1", l: "d1", k: "c1", j: "b1", h: "a1" }[note] || note}.jpg`);
    }
});

test("clicks outside the staff, repeated pitches and a 15th note are not entered", () => {
    const h = harness();
    h.note(150);
    h.note(85, 501);
    h.note(-1);
    assert.equal(h.requests.length, 0);
    h.note(85);
    h.note(86);
    assert.equal(h.requests.length, 1, "the same pitch twice is one note");
    const pitches = [95, 85];
    for (let i = 0; h.notes.length < 14; i++) h.note(pitches[i % 2]);
    const sent = h.requests.length;
    h.note(140);
    assert.equal(h.requests.length, sent);
    assert.equal(h.notes, "gfgfgfgfgfgfgf");
});

test("the pitch follows the staff when the page above it moves", () => {
    const h = harness();
    h.drawArea.getBoundingClientRect = () => ({ left: 0, right: 500, top: 200, bottom: 350 });
    h.note(285);
    assert.equal(h.notes, "g");
});

test("hovering previews the pitch in the next slot and clears it off the staff", () => {
    const h = harness();
    h.note(85);
    h.hover(95);
    assert.equal(h.byId("2").src, "/static/melody search tool/f.jpg");
    h.hover(95, 600);
    assert.equal(h.byId("2").src, "/static/melody search tool/-.jpg");
    assert.equal(h.byId("1").src, "/static/melody search tool/g.jpg", "entered notes stay");
    assert.equal(h.preloaded.length, 17, "every note image is fetched once up front");
});

test("each note scrolls the staff, never the page, to keep the next slot in view", () => {
    const h = harness();
    // a 100px-wide staff window over slots 60px apart, the first starting at 50px
    h.drawArea.getBoundingClientRect = () => ({ left: 0, right: 100, top: 0, bottom: 150 });
    h.drawArea.scrollLeft = 0;
    for (let i = 1; i <= 14; i++) {
        const image = h.byId(String(i));
        image.getBoundingClientRect = () => {
            const left = 50 + (i - 1) * 60 - h.drawArea.scrollLeft;
            return { left, right: left + 40 };
        };
        image.scrollIntoView = () => assert.fail("the page must not scroll");
    }
    h.note(85, 60);
    assert.equal(h.drawArea.scrollLeft, 50, "slot 2 (110–150px) brought into the 100px window");
    h.note(95, 60);
    assert.equal(h.drawArea.scrollLeft, 110, "then slot 3");
    h.byId("deleteOne").fire("click");
    assert.equal(h.drawArea.scrollLeft, 110, "slot 2 is still in view");
    h.drawArea.scrollLeft = 150;
    h.byId("deleteOne").fire("click");
    assert.equal(h.drawArea.scrollLeft, 50, "scrolled back to show slot 1 again");
    h.note(85, 60);
    h.byId("deleteAll").fire("click");
    assert.equal(h.drawArea.scrollLeft, 0, "clearing shows the clef again");
});

test("deleting with no notes does nothing", () => {
    const h = harness();
    h.byId("deleteOne").fire("click");
    h.note(85);
    assert.equal(h.notes, "g");
});

test("typing in a filter box searches once the user pauses", () => {
    const h = harness();
    h.note(85);
    h.requests[0].respond(200, page([]));
    for (const value of ["a", "al", "all"]) h.type("textSearch", value);
    assert.equal(h.requests.length, 1, "no search while typing");
    assert.equal(h.timers.length, 1);
    assert.equal(h.timers[0].delay, 300);
    h.runTimers();
    assert.equal(h.requests.length, 2);
    assert.equal(h.requests[1].url.searchParams.get("text"), "all");
});

test("a note entered while typing replaces the pending typed search", () => {
    const h = harness();
    h.note(85);
    h.type("genre", "A");
    h.note(95);
    assert.equal(h.timers.length, 0);
    assert.equal(h.requests.length, 2);
    assert.equal(h.requests[1].url.searchParams.get("genre"), "A");
});

test("a transposed search waits for a second note instead of matching every melody", () => {
    const h = harness();
    h.byId("searchTranspose").fire("click");
    assert.equal(h.requests.length, 0);
    h.note(85);
    assert.equal(h.requests.length, 0);
    assert.match(h.result.textContent, /Add a second note/);
    h.note(95);
    assert.equal(h.requests.length, 1);
    assert.equal(h.requests[0].url.searchParams.get("transpose"), "true");
    h.byId("searchExact").fire("click");
    h.byId("deleteOne").fire("click");
    assert.equal(h.requests.at(-1).url.searchParams.get("transpose"), "false");
    assert.equal(h.notes, "g");
});

test("switching an option searches again, and choosing the current one does not", () => {
    const h = harness();
    h.note(85);
    h.byId("searchBegin").fire("click");
    h.byId("searchExact").fire("click");
    assert.equal(h.requests.length, 1);
    h.byId("searchAnywhere").fire("click");
    assert.equal(h.requests.length, 2);
    assert.equal(h.requests[1].url.searchParams.get("anywhere"), "true");
});

test("results are written as text, so contributed HTML is shown, not run", () => {
    const h = harness();
    h.note(85);
    const attack = '<img src=x onerror="alert(1)">';
    h.requests[0].respond(200, page([chant({ incipit: attack, feast__name: attack, folio: null,
        genre__name: null, mode: null })]));
    const [where, melody] = h.rows[0].children;
    assert.equal(melody.children[0].children[0].textContent, attack);
    assert.equal(melody.children[0].href, "/chant/123/");
    assert.equal(melody.children[0].target, "_blank");
    assert.equal(melody.children[3].textContent, attack);
    assert.equal(melody.children[2].textContent, "1---g-f---4");
    assert.equal(melody.children[2].style.fontFamily, "volpiano");
    assert.equal(where.textContent, "CDfol.  | Mode: ", "nulls show as nothing, never as \"null\"");
    const html = [h.result, ...h.rows, where, melody].map(node => node.innerHTML).join("");
    assert.equal(html, "", "nothing is written as HTML");
});

test("a long result list is paged with Previous and Next", () => {
    const h = harness();
    let scrolledToResults = 0;
    h.result.scrollIntoView = () => scrolledToResults++;
    h.note(85);
    assert.equal(h.requests[0].url.searchParams.get("page"), "1");
    h.requests[0].respond(200, page(Array.from({ length: 50 }, (_, i) => chant({ incipit: `c${i}` })),
        { count: 120, pages: 3 }));
    assert.equal(h.result.children[0].textContent, "Search results (120 melodies) — showing 1–50");
    assert.equal(h.rows.length, 50);
    const [previous, label, next] = h.pager.children;
    assert.equal(label.textContent, "Page 1 of 3");
    assert.equal(previous.disabled, true);
    assert.equal(next.disabled, false);
    assert.equal(scrolledToResults, 0, "the first page does not move the page");

    next.fire("click");
    assert.equal(h.requests[1].url.searchParams.get("page"), "2");
    assert.equal(h.requests[1].url.searchParams.get("notes"), "g");
    h.requests[1].respond(503, "");
    h.result.children[0].children[0].fire("click");
    assert.equal(h.requests[2].url.searchParams.get("page"), "2", "Try again stays on the same page");
    h.requests[2].respond(200, page(Array.from({ length: 20 }, () => chant()),
        { count: 120, number: 3, pages: 3 }));
    assert.equal(h.result.children[0].textContent, "Search results (120 melodies) — showing 101–120");
    assert.equal(h.pager.children[2].disabled, true);
    assert.equal(scrolledToResults, 1, "another page brings its first result into view");

    h.note(95);
    assert.equal(h.requests[3].url.searchParams.get("page"), "1", "a new melody starts again from page 1");
});

test("Next clicked while a typed filter waits searches the new filter from page 1", () => {
    const h = harness();
    h.note(85);
    h.requests[0].respond(200, page(Array.from({ length: 50 }, () => chant()), { count: 120, pages: 3 }));
    h.pager.children[2].fire("click");
    h.requests[1].respond(200, page(Array.from({ length: 50 }, () => chant()),
        { count: 120, number: 2, pages: 3 }));
    h.type("genre", "A");
    h.pager.children[2].fire("click");
    assert.equal(h.timers.length, 0, "the typed search is replaced, not run twice");
    assert.equal(h.requests[2].url.searchParams.get("genre"), "A");
    assert.equal(h.requests[2].url.searchParams.get("page"), "1");

    h.requests[2].respond(200, page(Array.from({ length: 50 }, () => chant()), { count: 120, pages: 3 }));
    h.pager.children[2].fire("click");
    assert.equal(h.requests[3].url.searchParams.get("page"), "2", "with no filter waiting, Next keeps its page");
});

test("a single page of results has no page controls", () => {
    const h = harness();
    h.note(85);
    h.requests[0].respond(200, page([chant(), chant()]));
    assert.equal(h.result.children[0].textContent, "Search results (2 melodies)");
    assert.equal(h.pager, undefined);
});
