// Tests for the report page's pure functions (the code between BEGIN PURE / END PURE in report_template.html).
// Run: node test_report.js
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const tpl = fs.readFileSync(path.join(__dirname, "report_template.html"), "utf8");
const m = tpl.match(/\/\/ BEGIN PURE[^\n]*\n([\s\S]*?)\/\/ END PURE/);
assert(m, "PURE block not found in report_template.html");
const ctx = {};
vm.createContext(ctx);
vm.runInContext(m[1] + "\n;Object.assign(this, {STATUS_LABELS, weightedScore, normCompany, rankTop, daysBetween, addDays, " +
                "dueLabel, sourceName, roleMatches, SORT_COLS, sortBy, nextSort, searchLinks, claudePrompt, followupEmail, appliedOrLater});", ctx);
const P = ctx;

const arr = a => Array.from(a);  // arrays made in the vm sandbox have a different prototype
let passed = 0;
function test(name, fn) {
  try { fn(); passed++; } catch (e) { console.error(`FAIL ${name}\n  ${e.message}`); process.exitCode = 1; }
}

const role = (company, title, parts, pay = 150000, extra = {}) =>
  ({ key: `${company}|${title}`.toLowerCase(), company, title, parts, pay, location: "Remote - US", source: "Greenhouse (x)",
     sections: ["match"], ...extra });
const P3 = { role: { pts: 3 }, travel: { pts: -2 } };

test("weightedScore applies multipliers and defaults to 1", () => {
  assert.strictEqual(P.weightedScore(P3, {}), 1);
  assert.strictEqual(P.weightedScore(P3, { travel: 0 }), 3);
  assert.strictEqual(P.weightedScore(P3, { role: 0.5, travel: 2 }), -2.5);
  assert.strictEqual(P.weightedScore({}, {}), 0);
});

test("rankTop orders by weighted score, then pay, and limits per company", () => {
  const roles = [
    role("Acme Inc.", "TAM", { role: { pts: 3 } }, 120000),
    role("acme", "TAM II", { role: { pts: 3 } }, 130000),
    role("Acme", "TAM III", { role: { pts: 3 } }, 140000),
    role("Beta", "SE", { role: { pts: 1 }, colorado: { pts: 2 } }, 100000),
  ];
  const top = arr(P.rankTop(roles, {}, 3, 2).map(r => r.title));
  assert.deepStrictEqual(top, ["TAM III", "TAM II", "SE"]);               // third Acme role skipped
  const reweighted = arr(P.rankTop(roles, { role: 0 }, 2, 2).map(r => r.title));
  assert.deepStrictEqual(reweighted, ["SE", "TAM III"]);
});

test("Python and JS agree on company normalization", () => {
  assert.strictEqual(P.normCompany("Acme Technologies, Inc."), "acme");
  assert.strictEqual(P.normCompany("STN Incorporated"), "stn incorporated");
});

test("countdown math", () => {
  assert.strictEqual(P.addDays("2026-11-30", 7), "2026-12-07");
  assert.strictEqual(P.addDays("2026-12-30", 3), "2027-01-02");
  assert.strictEqual(P.daysBetween("2026-11-30", "2026-12-07"), 7);
  assert.deepStrictEqual({ ...P.dueLabel("2026-12-07", "2026-11-30") }, { text: "due in 7 days", cls: "soon" });
  assert.deepStrictEqual({ ...P.dueLabel("2026-12-01", "2026-11-30") }, { text: "due in 1 day", cls: "soon" });
  assert.deepStrictEqual({ ...P.dueLabel("2026-12-07", "2026-12-07") }, { text: "due today", cls: "due" });
  assert.deepStrictEqual({ ...P.dueLabel("2026-12-07", "2026-12-08") }, { text: "overdue 1 day", cls: "due" });
});

test("filters: search, status, company, source, new, pay", () => {
  const r = role("Ethena", "Customer Success Engineer", {}, 140000, { sections: ["match", "new"], source: "Lever (ethena)" });
  const f = (o) => ({ q: "", status: "", company: "", source: "", newOnly: false, hasPay: false, ...o });
  assert(P.roleMatches(r, {}, f({ q: "success ethena" })));
  assert(!P.roleMatches(r, {}, f({ q: "samsara" })));
  assert(P.roleMatches(r, { note: "used the 1-page résumé" }, f({ q: "résumé" })));
  assert(P.roleMatches(r, { status: "applied" }, f({ status: "applied" })));
  assert(!P.roleMatches(r, {}, f({ status: "applied" })));
  assert(P.roleMatches(r, { status: "offer" }, f({ status: "tracked" })));
  assert(!P.roleMatches(r, { status: "offer" }, f({ status: "untracked" })));
  assert(P.roleMatches(r, {}, f({ company: "ethena", source: "Lever", newOnly: true, hasPay: true })));
  assert(!P.roleMatches({ ...r, pay: null, sections: ["nopay"] }, {}, f({ hasPay: true })));
  assert(!P.roleMatches({ ...r, sections: ["match"] }, {}, f({ newOnly: true })));
});

const STATUSES = ["", "interested", "applied", "interviewing", "offer", "rejected", "withdrawn"];
const sctx = (recs = {}, extra = {}) => ({ weights: {}, rec: k => recs[k] || {}, statuses: STATUSES, ...extra });
const by = (list, col, dir, c = sctx()) => arr(P.sortBy(list, col, dir, c).map(r => r.company));

test("sort by company, A→Z ignoring case, and Z→A", () => {
  const list = [role("zebra", "x", {}), role("Acme", "x", {}), role("beta", "x", {})];
  assert.deepStrictEqual(by(list, "company", "asc"), ["Acme", "beta", "zebra"]);
  assert.deepStrictEqual(by(list, "company", "desc"), ["zebra", "beta", "Acme"]);
});

test("sort by pay, score and listed date; blanks always last", () => {
  const a = role("A", "x", { role: { pts: 1 } }, 200000, { posted: "2026-11-01" });
  const b = role("B", "y", { role: { pts: 3 } }, 100000, { first_seen: "2026-11-20" });
  const n = role("N", "z", { role: { pts: 2 } }, null);
  assert.deepStrictEqual(by([n, b, a], "pay", "desc"), ["A", "B", "N"]);
  assert.deepStrictEqual(by([n, b, a], "pay", "asc"), ["B", "A", "N"]);     // no pay stays at the bottom
  assert.deepStrictEqual(by([a, n, b], "score", "desc"), ["B", "N", "A"]);
  assert.deepStrictEqual(by([a, n, b], "listed", "desc"), ["B", "A", "N"]); // posted, else first seen
  assert.deepStrictEqual(by([a, b], "score", "desc", sctx({}, { weights: { role: -1 } })), ["A", "B"]); // uses weights
});

test("text columns: numbers inside text sort naturally; ties go to best score", () => {
  const list = [role("A", "Engineer 10", {}), role("B", "Engineer 9", {}), role("C", "engineer 9", { role: { pts: 5 } })];
  assert.deepStrictEqual(by(list, "title", "asc"), ["C", "B", "A"]);
});

test("status sorts in pipeline order, then most recent change; untracked last", () => {
  const recs = { "a|x": { status: "offer", status_date: "2026-11-01" }, "b|x": { status: "applied", status_date: "2026-11-02" },
                 "c|x": { status: "applied", status_date: "2026-11-05" } };
  const list = [role("A", "x", {}), role("B", "x", {}), role("C", "x", {}), role("D", "x", {})];
  assert.deepStrictEqual(by(list, "status", "asc", sctx(recs)), ["C", "B", "A", "D"]);
  assert.deepStrictEqual(by(list, "followup", "asc", sctx(recs)), ["A", "B", "C", "D"]);   // nobody has one: original order kept
});

test("notes and source columns", () => {
  const list = [role("A", "x", {}, 1, { flags: ["travel up to 25%"], source: "Lever (a)" }),
                role("B", "x", {}, 1, { flags: [], source: "Ashby (b)" })];
  assert.deepStrictEqual(by(list, "notes", "asc"), ["A", "B"]);   // roles with no notes are listed last
  assert.deepStrictEqual(by(list, "source", "asc"), ["B", "A"]);
});

test("appliedOrLater: Applied and later statuses leave Top picks", () => {
  for (const s of ["applied", "interviewing", "offer", "rejected", "withdrawn"]) assert(P.appliedOrLater(s, STATUSES), s);
  for (const s of ["", "interested", undefined]) assert(!P.appliedOrLater(s, STATUSES), String(s));
  // Used with rankTop: the next-best role fills the slot an applied role leaves.
  const roles = [role("A", "x", { role: { pts: 9 } }), role("B", "x", { role: { pts: 5 } }), role("C", "x", { role: { pts: 1 } })];
  const recs = { "a|x": { status: "applied" } };
  const picks = P.rankTop(roles.filter(r => !P.appliedOrLater((recs[r.key] || {}).status, STATUSES)), {}, 2, 2);
  assert.deepStrictEqual(arr(picks).map(r => r.company), ["B", "C"]);
});

test("header clicks: first direction, reverse, then back to the section default", () => {
  assert.deepStrictEqual(arr(P.nextSort(["pay", "desc"], "company", ["pay", "desc"])), ["company", "asc"]);
  assert.deepStrictEqual(arr(P.nextSort(["company", "asc"], "company", ["pay", "desc"])), ["company", "desc"]);
  assert.deepStrictEqual(arr(P.nextSort(["company", "desc"], "company", ["pay", "desc"])), ["pay", "desc"]);
  assert.deepStrictEqual(arr(P.nextSort(["pay", "desc"], "pay", ["pay", "desc"])), ["pay", "asc"]);
  assert.strictEqual(P.nextSort(["pay", "asc"], "pay", null), null);           // Top picks: back to ranked order
  assert.deepStrictEqual(arr(P.nextSort(null, "listed", null)), ["listed", "desc"]);
  for (const k of Object.keys(P.SORT_COLS)) assert(P.SORT_COLS[k].label, k);
});

test("contact helpers build safe, specific links and drafts", () => {
  const r = role("Ethena", "Customer Success Engineer", {}, 140000, { url: "https://jobs.lever.co/ethena/abc" });
  const links = P.searchLinks(r);
  assert(links.every(l => l.url.startsWith("https://")));
  assert(links[0].url.includes(encodeURIComponent("Ethena recruiter")));
  const prompt = P.claudePrompt(r, { applied_date: "2026-11-30" });
  assert(prompt.includes("Customer Success Engineer") && prompt.includes("2026-11-30") && prompt.includes("Don't guess email"));
  const email = P.followupEmail(r, { applied_date: "2026-11-30" });
  assert(email.startsWith("Subject: Following up on my Customer Success Engineer application"));
  assert(email.includes("on 2026-11-30"));
});

console.log(process.exitCode ? "FAILED" : `OK (${passed} tests)`);
