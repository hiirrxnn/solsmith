// Rebuilds SolSmith-review.pptx. Not part of the package, not covered by the
// test suite, and it needs a dependency the project does not declare:
//
//     npm install pptxgenjs && node docs/slides/deck.js docs/slides/SolSmith-review.pptx
//
// Fonts are Georgia and Arial deliberately. Cambria and Calibri are the usual
// safe pair, but neither is installed on the machine this deck is presented
// from -- Keynote substitutes them, the substitute has different widths, and
// two slides that fit in PowerPoint overflow on the night. Georgia and Arial
// ship with both macOS and Windows.
//
// Numbers are READ, not transcribed. An earlier version carried them as
// literals and was stale within a day -- it claimed 590 tests against 597, and
// the same habit had already put "48 repairs" on three pages beneath a funnel
// reading 63. Both figures below come from the same artefact the results
// chapter is generated from, and the test count from pytest itself.
//
// Deliberately no fallback. A build script that quietly ships last week's
// number when the artefact is missing is worse than one that stops.
const { execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..", "..");

function artefact() {
  const f = path.join(ROOT, "rq1-smartbugs-deterministic.json");
  if (!fs.existsSync(f)) {
    throw new Error(`no ${f} -- regenerate it with scripts/run_corpus.py before the deck`);
  }
  return JSON.parse(fs.readFileSync(f, "utf8")).summary;
}

// This is the number COLLECTED, so the slides say "none failing", not "all passing":
// two tests skip on a machine with a real .env rather than overwrite it.
function testCount() {
  const out = execFileSync(path.join(ROOT, ".venv/bin/python"),
                           ["-m", "pytest", "--collect-only", "-q"],
                           { cwd: ROOT, encoding: "utf8" });
  const m = out.match(/(\d+) tests collected/);
  if (!m) throw new Error("could not read the test count from pytest --collect-only");
  return Number(m[1]);
}

// The headline figures, from the function the results chapter itself is checked
// against (`results_table.headline_figures`), so the deck cannot disagree with it.
//
// `repaired` is contracts whose exploit was demonstrated and then closed. It is NOT
// the funnel's `verified`, which also counts a contract with only a gas rewrite
// accepted. The two coincided at 63 when this deck was first built, so it read the
// funnel; they are 92 and 103 on the final pipeline, and a rebuild would have put
// 103 under the words "repairs proven" without a single literal being wrong.
function headline() {
  const code = [
    "import json, sys",
    "from collections import Counter",
    "sys.path.insert(0, 'scripts')",
    "import results_table as rt",
    "d = json.load(open('rq1-smartbugs-deterministic.json'))",
    "l = json.load(open('rq1-smartbugs-llm.json'))",
    "h = rt.headline_figures(d, l)",
    "c = Counter(x for r in d['rows'] for x in r['reject_reasons'])",
    "h['det_blind'] = c['equivalence: actor blind (undecided)']",
    "print(json.dumps(h))",
  ].join("\n");
  const out = execFileSync(path.join(ROOT, ".venv/bin/python"), ["-c", code],
                           { cwd: ROOT, encoding: "utf8" });
  return JSON.parse(out.trim().split("\n").pop());
}

const SUMMARY = artefact();
const H = headline();
const N_CONTRACTS = String(SUMMARY.funnel.discovered);
const N_REPAIRED = String(H.repaired);
const N_TESTS = String(testCount());

const PptxGenJS = require("pptxgenjs");

const INK="141B2D", INK2="212C47", CARD="2A3652";
const PAPER="FFFFFF", SOFT="F2F5F9", SLATE="5B667B", MIST="9BA6BB", FAINT="6B7791";
const RED="B3261E", REDLT="E8806E", REDSOFT="FBECEA";
const GREEN="2E7D57", GREENSOFT="E9F3EE";
const HEAD="Georgia", BODY="Arial", NUM="Arial";

const pres = new PptxGenJS();
pres.layout = "LAYOUT_WIDE";            // 13.33 x 7.5
const W = 13.33, M = 0.8, CW = W - 2*M; // content width 11.73

const pill = (s, x, y, w, h, fill) =>
  s.addShape(pres.ShapeType.roundRect, { x, y, w, h, fill:{color:fill}, line:{type:"none"}, rectRadius: h/2 });
const card = (s, x, y, w, h, fill) =>
  s.addShape(pres.ShapeType.roundRect, { x, y, w, h, fill:{color:fill}, line:{type:"none"}, rectRadius: 0.09 });
const dot = (s, x, y, d, fill, label, labelColor="FFFFFF") => {
  s.addShape(pres.ShapeType.ellipse, { x, y, w:d, h:d, fill:{color:fill}, line:{type:"none"} });
  s.addText(label, { x, y, w:d, h:d, isTextBox:true, margin:0, align:"center", valign:"middle",
                     fontFace:HEAD, fontSize:19, bold:true, color:labelColor });
};
const kicker = (s, text, color) =>
  s.addText(text, { x:M, y:0.58, w:CW, h:0.3, isTextBox:true, margin:0, fontFace:BODY,
                    fontSize:11.5, bold:true, charSpacing:1.6, color });
const title = (s, text, color=INK, size=34) =>
  s.addText(text, { x:M, y:0.90, w:CW, h:1.00, isTextBox:true, margin:0, valign:"top",
                    fontFace:HEAD, fontSize:size, bold:true, color, lineSpacingMultiple:1.05 });
const sub = (s, text, y=1.85, color=SLATE, w=CW-1.0) =>
  s.addText(text, { x:M, y, w, h:0.6, isTextBox:true, margin:0, fontFace:BODY,
                    fontSize:15.5, color, lineSpacingMultiple:1.25 });

/* ───────── 1 · title (dark) ───────── */
let s = pres.addSlide();
s.background = { color: INK };
s.addText("SolSmith", { x:M, y:1.78, w:CW, h:1.1, isTextBox:true, margin:0,
                        fontFace:HEAD, fontSize:64, bold:true, color:"FFFFFF" });
s.addText("Making sure a bug fix is really a fix.", { x:M, y:2.98, w:10.5, h:0.62,
          isTextBox:true, margin:0, fontFace:BODY, fontSize:25, color:"C9D2E2" });
s.addText("We repair smart contracts — then prove the repair worked by watching a real attacker fail.",
          { x:M, y:3.66, w:10.8, h:0.5, isTextBox:true, margin:0, fontFace:BODY, fontSize:15, color:MIST });

const t1 = [[N_CONTRACTS,"real hacked contracts tested"],[N_REPAIRED,"repairs proven, not assumed"],[N_TESTS,"automated tests, none failing"]];
t1.forEach(([n,l],i) => {
  const x = M + i*(3.71+0.30);
  card(s, x, 4.62, 3.71, 1.16, INK2);
  s.addText(n, { x:x+0.34, y:4.78, w:3.0, h:0.5, isTextBox:true, margin:0,
                 fontFace:NUM, fontSize:30, bold:true, color: i===1 ? REDLT : "FFFFFF" });
  s.addText(l, { x:x+0.34, y:5.30, w:3.1, h:0.34, isTextBox:true, margin:0,
                 fontFace:BODY, fontSize:12, color:MIST });
});
s.addText("M.Tech Thesis Review  ·  November 2026", { x:M, y:6.62, w:CW, h:0.32,
          isTextBox:true, margin:0, fontFace:BODY, fontSize:12, color:FAINT });
s.addNotes("Open here. Smart contracts hold real money. When one has a bug, money gets stolen, "
 + "so tools were built to repair them automatically. Nobody actually checks that those repairs "
 + "worked — they check that a scanner stopped complaining. That is the gap this thesis closes.");

/* ───────── 2 · the problem ───────── */
s = pres.addSlide();
kicker(s, "THE PROBLEM", RED);
title(s, "Nobody checks that the fix actually worked");

s.addText([
 {text:"Smart contracts hold real money. When one has a bug, money gets stolen — so tools were built to repair those bugs automatically.", options:{breakLine:true, paraSpaceAfter:13}},
 {text:"Every one of them checks its own work the same way: apply the fix, re-run a scanner, and if the scanner stops complaining, call it fixed.", options:{breakLine:true, paraSpaceAfter:13}},
 {text:"So we tested whether that is safe. We wrote five different fixes for one contract, then checked each one by hand.", options:{}},
], { x:M, y:2.08, w:5.45, h:3.3, isTextBox:true, margin:0, valign:"top",
     fontFace:BODY, fontSize:15, color:SLATE, lineSpacingMultiple:1.32 });

card(s, 6.72, 1.98, 5.81, 3.55, SOFT);
s.addText("Five fixes. One contract.", { x:7.06, y:2.24, w:5.2, h:0.32, isTextBox:true, margin:0,
          fontFace:HEAD, fontSize:14.5, bold:true, color:INK });
const rows = [true, false, true, true, false];
rows.forEach((broken, i) => {
  const y = 2.84 + i*0.505;
  s.addText("Fix " + (i+1), { x:7.06, y:y+0.04, w:0.72, h:0.3, isTextBox:true, margin:0,
            fontFace:BODY, fontSize:12.5, bold:true, color:INK });
  pill(s, 7.86, y, 1.92, 0.35, GREENSOFT);
  s.addText("scanner: clean", { x:7.86, y, w:1.92, h:0.35, isTextBox:true, margin:0,
            align:"center", valign:"middle", fontFace:BODY, fontSize:11.5, bold:true, color:GREEN });
  if (broken) {
    pill(s, 9.94, y, 2.32, 0.35, REDSOFT);
    s.addText("breaks a feature", { x:9.94, y, w:2.32, h:0.35, isTextBox:true, margin:0,
              align:"center", valign:"middle", fontFace:BODY, fontSize:11.5, bold:true, color:RED });
  }
});
s.addText("A scanner cannot tell a working fix from a broken one.", { x:M, y:5.82, w:CW, h:0.42,
          isTextBox:true, margin:0, fontFace:HEAD, fontSize:19, bold:true, color:INK });
s.addText("It only knows that the warning went away.", { x:M, y:6.28, w:CW, h:0.36,
          isTextBox:true, margin:0, fontFace:BODY, fontSize:15, color:SLATE });
s.addNotes("Land the five rows slowly. All five silenced the scanner — that is the green column. "
 + "Three of them broke a feature honest users depend on. If the scanner is your proof, you ship "
 + "all three and never find out.");

/* ───────── 3 · what we built ───────── */
s = pres.addSlide();
kicker(s, "WHAT WE BUILT", RED);
title(s, "A repair system with three parts");
sub(s, "Give it a contract and everything it touches is real — a real compiler, a real scanner, real running costs. Nothing is simulated.");

const parts = [
 ["1","It finds the weakness", INK,
  "Compiles the contract for real, measures what it actually costs to run, and puts the standard industry scanner over it."],
 ["2","It looks up how real code solves this", INK,
  "We built a searchable map of about 97,000 functions taken from live contracts — 211,893 facts, linked together — and it asks that map how this situation is normally handled."],
 ["3","It writes a fix, then has to prove it", RED,
  "A fix is never accepted because it looks right. It is accepted only if it survives the two tests on the next slide."],
];
parts.forEach(([n, h, col, b], i) => {
  const y = 2.80 + i*1.40;
  dot(s, M, y, 0.58, col, n);
  s.addText(h, { x:M+0.92, y:y-0.03, w:CW-0.92, h:0.36, isTextBox:true, margin:0,
            fontFace:HEAD, fontSize:19, bold:true, color:INK });
  s.addText(b, { x:M+0.92, y:y+0.44, w:CW-1.05, h:0.75, isTextBox:true, margin:0,
            fontFace:BODY, fontSize:14.5, color:SLATE, lineSpacingMultiple:1.3 });
});
s.addNotes("Part two is the knowledge graph — call it a map of real code, not a database. "
 + "The point is that the fix is informed by how thousands of real contracts handled the same "
 + "shape of problem, instead of a model guessing from memory.");

/* ───────── 4 · the contribution ───────── */
s = pres.addSlide();
kicker(s, "OUR CONTRIBUTION", RED);
title(s, "Every fix has to pass two tests");
sub(s, "Instead of asking a scanner, we compare how the two versions of the contract actually behave when you run them.");

const tests = [
 ["1","Honest users notice nothing", INK, SOFT,
  "Thousands of ordinary inputs go into both versions. Every single one must come back identical — same outputs, same balances, same receipts."],
 ["2","The attacker can no longer rob it", RED, REDSOFT,
  "We write a real attacking contract. It must genuinely steal from the original, and then genuinely fail against the fixed one."],
];
tests.forEach(([n, h, col, fill, b], i) => {
  const x = M + i*(5.71+0.31);
  card(s, x, 2.62, 5.71, 2.55, fill);
  dot(s, x+0.38, 2.94, 0.52, col, n);
  s.addText(h, { x:x+0.38, y:3.60, w:5.05, h:0.4, isTextBox:true, margin:0,
            fontFace:HEAD, fontSize:18, bold:true, color:INK });
  s.addText(b, { x:x+0.38, y:4.14, w:4.98, h:0.85, isTextBox:true, margin:0,
            fontFace:BODY, fontSize:14, color:SLATE, lineSpacingMultiple:1.28 });
});
s.addText("The second test is what nobody else does.", { x:M, y:5.46, w:CW, h:0.42,
          isTextBox:true, margin:0, fontFace:HEAD, fontSize:21, bold:true, color:INK });
s.addText([
 {text:"Without it, ", options:{color:SLATE}},
 {text:"deleting a function counts as a fix", options:{bold:true, color:INK}},
 {text:" — the scanner is happy, nothing obvious broke, and nothing at all has been proven. We claim a repair only after watching the theft happen and then watching it stop.", options:{color:SLATE}},
], { x:M, y:5.96, w:CW, h:0.8, isTextBox:true, margin:0, fontFace:BODY, fontSize:15, lineSpacingMultiple:1.32 });
s.addNotes("Spend the most time here — test two is the thesis. The formal name is the existential "
 + "half of conditional equivalence; do not say that unless she asks for the formal statement.");

/* ───────── 5 · where it stands (dark) ───────── */
s = pres.addSlide();
s.background = { color: INK };
kicker(s, "WHERE IT STANDS", REDLT);
title(s, `Proven on ${N_CONTRACTS} real hacked contracts`, "FFFFFF");

const nums = [[N_CONTRACTS,"real hacked contracts,\nnone of them chosen by us"],
              [N_REPAIRED,"repairs verified by watching\nthe attack succeed, then fail"],
              [N_TESTS,"automated tests,\nnone failing"]];
nums.forEach(([n,l],i) => {
  const x = M + i*(3.71+0.30);
  card(s, x, 1.94, 3.71, 1.34, INK2);
  s.addText(n, { x:x+0.34, y:2.08, w:3.0, h:0.5, isTextBox:true, margin:0,
            fontFace:NUM, fontSize:30, bold:true, color: i===1 ? REDLT : "FFFFFF" });
  s.addText(l, { x:x+0.34, y:2.60, w:3.15, h:0.58, isTextBox:true, margin:0,
            fontFace:BODY, fontSize:11.5, color:MIST, lineSpacingMultiple:1.22 });
});

s.addText([
 {text:"The headline result.  ", options:{bold:true, color:"FFFFFF"}},
 {text:"Judge fixes the way every existing tool does — the scanner goes quiet — and the system would ship ", options:{color:"BFC9DA"}},
 {text:`${H.det_shipped} fixes`, options:{bold:true, color:REDLT}},
 {text:`. Our check keeps ${H.det_verified_rounds}. It proves ${H.det_refuted} wrong — ${H.det_lockout} lock honest users out, ${H.det_benign} change what they see, ${H.det_vacuous} leave the attacker winning — and says “undecided” about another ${H.det_blind}, where no attack could be shown at all.`, options:{color:"BFC9DA"}},
], { x:M, y:3.52, w:CW, h:1.05, isTextBox:true, margin:0, fontFace:BODY, fontSize:15.5, lineSpacingMultiple:1.3 });

s.addText("WHAT IS STILL TO DO — AND WE SAY SO OPENLY", { x:M, y:4.74, w:CW, h:0.3,
          isTextBox:true, margin:0, fontFace:BODY, fontSize:11, bold:true, charSpacing:1.4, color:FAINT });
const todo = [
 ["Reaching more bugs","Sometimes our attacker cannot break into the original at all. Then we record “undecided”, never “fixed”. Still the biggest gap."],
 ["Attacks that take several steps","Front-running and gas-limit attacks span several transactions, and our attacker makes one. Declared out of scope, not a hidden hole."],
 ["The AI trails the rule book",`Hand-written rules repair ${H.repaired} contracts; the language model, ${H.llm_repaired}. The same check judges both, so the gap is the writer's.`],
];
todo.forEach(([h,b],i) => {
  const x = M + i*(3.71+0.30);
  card(s, x, 5.10, 3.71, 1.46, CARD);
  s.addText(h, { x:x+0.32, y:5.28, w:3.15, h:0.3, isTextBox:true, margin:0,
            fontFace:HEAD, fontSize:14, bold:true, color:"FFFFFF" });
  s.addText(b, { x:x+0.32, y:5.64, w:3.15, h:0.85, isTextBox:true, margin:0,
            fontFace:BODY, fontSize:10.5, color:MIST, lineSpacingMultiple:1.24 });
});
s.addNotes("Close on the honesty. The gaps are measured and written down rather than hidden — "
 + "that is the strongest position to be in at a review. Then offer the live demo: "
 + "localhost:8000, pick a contract, about a minute.");

pres.writeFile({ fileName: process.argv[2] }).then(f => console.log("wrote", f));
