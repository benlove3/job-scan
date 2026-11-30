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
                "dueLabel, sourceName, roleMatches, sortRoles, searchLinks, claudePrompt, followupEmail});", ctx);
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

test("sorting", () => {
  const a = role("B", "x", { role: { pts: 1 } }, 200000, { posted: "2026-11-01" });
  const b = role("a", "y", { role: { pts: 3 } }, 100000, { posted: "2026-11-20" });
  assert.deepStrictEqual(arr(P.sortRoles([b, a], "pay", {}).map(r => r.company)), ["B", "a"]);
  assert.deepStrictEqual(arr(P.sortRoles([a, b], "score", {}).map(r => r.company)), ["a", "B"]);
  assert.deepStrictEqual(arr(P.sortRoles([a, b], "newest", {}).map(r => r.company)), ["a", "B"]);
  assert.deepStrictEqual(arr(P.sortRoles([a, b], "company", {}).map(r => r.company)), ["a", "B"]);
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
