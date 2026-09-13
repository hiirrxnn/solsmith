"""Rebuilds docs/slides/SolSmith-review.pptx.

Not part of the package and not covered by the test suite. Needs a dependency
the project does not declare:

    pip install python-pptx
    python docs/slides/make_deck.py

The numbers in the deck are transcribed from docs/RESULTS.md, which is itself
generated from the run artefacts. If a corpus rerun moves them, edit them here
too -- nothing checks this file against the artefacts.
"""
import pathlib

from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR

INK    = RGBColor(0x14, 0x1B, 0x2D)
MUTED  = RGBColor(0x5B, 0x66, 0x7B)
ACCENT = RGBColor(0xC2, 0x56, 0x1F)
RULE   = RGBColor(0xDC, 0xE1, 0xE8)
PAPER  = RGBColor(0xFF, 0xFF, 0xFF)
SOFT   = RGBColor(0xF4, 0xF6, 0xF9)
WHITE  = RGBColor(0xFF, 0xFF, 0xFF)
FONT   = "Arial"

W, H = Inches(13.333), Inches(7.5)
M     = Inches(0.95)          # left margin
CW    = W - 2 * M             # content width

prs = Presentation()
prs.slide_width, prs.slide_height = W, H
BLANK = prs.slide_layouts[6]


def bg(slide, color):
    f = slide.background.fill
    f.solid()
    f.fore_color.rgb = color


def box(slide, x, y, w, h):
    tb = slide.shapes.add_textbox(x, y, w, h)
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    return tf


def para(tf, text, size, color, bold=False, space_before=0, space_after=0,
         first=False, line=1.25, align=PP_ALIGN.LEFT):
    p = tf.paragraphs[0] if first else tf.add_paragraph()
    p.alignment = align
    p.space_before = Pt(space_before)
    p.space_after = Pt(space_after)
    p.line_spacing = line
    r = p.add_run()
    r.text = text
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.color.rgb = color
    r.font.name = FONT
    return p


def rich(tf, chunks, size, space_before=0, space_after=0, first=False, line=1.3):
    """chunks: list of (text, color, bold)"""
    p = tf.paragraphs[0] if first else tf.add_paragraph()
    p.space_before = Pt(space_before)
    p.space_after = Pt(space_after)
    p.line_spacing = line
    for text, color, bold in chunks:
        r = p.add_run()
        r.text = text
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = color
        r.font.name = FONT
    return p


def rule(slide, y, w=None, color=RULE, thick=Pt(1.25)):
    ln = slide.shapes.add_connector(1, M, y, M + (w or CW), y)
    ln.line.color.rgb = color
    ln.line.width = thick
    return ln


def panel(slide, x, y, w, h, color=SOFT):
    sh = slide.shapes.add_shape(5, x, y, w, h)   # rounded rectangle
    sh.fill.solid()
    sh.fill.fore_color.rgb = color
    sh.line.fill.background()
    sh.shadow.inherit = False
    try:
        sh.adjustments[0] = 0.04
    except Exception:
        pass
    return sh


def header(slide, kicker, title, sub=None):
    tf = box(slide, M, Inches(0.62), CW, Inches(0.3))
    p = para(tf, kicker.upper(), 12.5, ACCENT, bold=True, first=True)
    for r in p.runs:
        r.font.name = FONT
    tf2 = box(slide, M, Inches(1.02), CW, Inches(0.9))
    para(tf2, title, 33, INK, bold=True, first=True, line=1.08)
    y = Inches(1.92)
    if sub:
        tf3 = box(slide, M, y, CW - Inches(0.6), Inches(0.5))
        para(tf3, sub, 15.5, MUTED, first=True, line=1.3)
        y = Inches(2.42)
    rule(slide, y)
    return y + Inches(0.34)


def notes(slide, text):
    slide.notes_slide.notes_text_frame.text = text


def bullets(slide, y, items, size=17, gap=15, dot_color=ACCENT):
    """items: list of (bold_lead, rest) — bold_lead may be ''"""
    tf = box(slide, M + Inches(0.34), y, CW - Inches(0.34), Inches(3.4))
    for i, (lead, rest) in enumerate(items):
        chunks = []
        if lead:
            chunks.append((lead, INK, True))
        if rest:
            chunks.append((rest, INK if not lead else MUTED, False))
        rich(tf, chunks, size, space_before=0 if i == 0 else gap, first=(i == 0))
    # dots
    for i in range(len(items)):
        pass
    return tf


# ───────────────────────── Slide 1 — title ─────────────────────────
s = prs.slides.add_slide(BLANK)
bg(s, INK)

bar = s.shapes.add_shape(1, Inches(0), Inches(0), Inches(0.16), H)
bar.fill.solid(); bar.fill.fore_color.rgb = ACCENT; bar.line.fill.background()
bar.shadow.inherit = False

tf = box(s, M, Inches(2.05), Inches(10.6), Inches(0.4))
para(tf, "M.TECH THESIS", 13, RGBColor(0xE8, 0x9A, 0x6A), bold=True, first=True)

tf = box(s, M, Inches(2.55), Inches(10.9), Inches(1.5))
para(tf, "SolSmith", 62, WHITE, bold=True, first=True, line=1.0)

tf = box(s, M, Inches(3.72), Inches(10.4), Inches(1.2))
para(tf, "Making sure a bug fix is really a fix.", 26,
     RGBColor(0xC6, 0xCE, 0xDC), first=True, line=1.25)

rule(s, Inches(5.05), w=Inches(2.6), color=RGBColor(0x3A, 0x45, 0x5E), thick=Pt(2))

tf = box(s, M, Inches(5.38), Inches(11.0), Inches(1.2))
para(tf, "We repair smart contracts — and then prove the repair worked, "
         "by watching a real attacker fail.", 16,
     RGBColor(0x9A, 0xA5, 0xBA), first=True, line=1.4)

notes(s, "One sentence to open with: smart contracts hold real money, and today "
         "nobody actually checks that a security fix worked — they just check "
         "that a scanner stopped complaining. That is the gap this thesis closes.")

# ───────────────────────── Slide 2 — the problem ─────────────────────────
s = prs.slides.add_slide(BLANK)
bg(s, PAPER)
y = header(s, "The problem",
           "Today, nobody checks that the fix actually worked",
           "Smart contracts hold real money. When one has a bug, money gets stolen. "
           "So tools were built to fix those bugs automatically.")

bullets(s, y, [
    ("The way everyone checks a fix today:  ",
     "apply the fix, re-run a scanner, and if the scanner stops complaining, call it fixed."),
    ("We tested whether that is safe.  ",
     "We took one contract and wrote five different fixes for it."),
], size=17.5, gap=16)

# stat strip
py = Inches(4.5)
panel(s, M, py, CW, Inches(1.55))
stats = [
    ("5", "fixes written for\none contract", MUTED),
    ("5", "of them made the\nscanner go quiet", MUTED),
    ("3", "of those five shipped\na BROKEN contract", ACCENT),
]
colw = (CW - Inches(0.8)) / 3
for i, (num, label, col) in enumerate(stats):
    x = M + Inches(0.4) + colw * i
    tfn = box(s, x, py + Inches(0.26), colw, Inches(0.6))
    para(tfn, num, 40, col, bold=True, first=True, line=1.0)
    tfl = box(s, x + Inches(0.72), py + Inches(0.34), colw - Inches(0.8), Inches(0.9))
    for j, line in enumerate(label.split("\n")):
        para(tfl, line, 13.5, MUTED if col is MUTED else ACCENT,
             bold=(col is ACCENT), first=(j == 0), line=1.25)

tf = box(s, M, Inches(6.35), CW, Inches(0.6))
rich(tf, [("A scanner cannot tell a working fix from a broken one. ", INK, True),
          ("It only knows the warning went away.", MUTED, False)], 18, first=True)

notes(s, "Land the 5 / 5 / 3 slowly. All five silenced the scanner. Three of them "
         "broke a feature that honest users depend on. If the scanner is your proof, "
         "you ship all three.")

# ───────────────────────── Slide 3 — what we built ─────────────────────────
s = prs.slides.add_slide(BLANK)
bg(s, PAPER)
y = header(s, "What we built",
           "A repair system with three parts",
           "Give it a contract. It works on real code with real tools — nothing is simulated.")

cards = [
    ("1", "It finds the weakness",
     "Compiles the contract for real, measures its real running cost, and runs the "
     "standard industry scanner over it."),
    ("2", "It looks up how real code solves it",
     "A searchable map of about 97,000 real functions taken from live contracts "
     "— 211,937 facts, linked together. It asks that map how this situation "
     "is normally handled."),
    ("3", "It writes a fix — then has to prove it",
     "The fix is not accepted because it looks right. It is accepted only if it "
     "survives the two tests on the next slide."),
]
cy = y + Inches(0.04)
ch = Inches(1.24)
for i, (num, title, body) in enumerate(cards):
    top = cy + (ch + Inches(0.20)) * i
    panel(s, M, top, CW, ch)
    tfn = box(s, M + Inches(0.42), top + Inches(0.3), Inches(0.6), Inches(0.7))
    para(tfn, num, 30, ACCENT, bold=True, first=True, line=1.0)
    tft = box(s, M + Inches(1.15), top + Inches(0.24), CW - Inches(1.6), Inches(0.4))
    para(tft, title, 19, INK, bold=True, first=True, line=1.1)
    tfb = box(s, M + Inches(1.15), top + Inches(0.62), CW - Inches(1.7), Inches(0.6))
    para(tfb, body, 14.5, MUTED, first=True, line=1.3)

notes(s, "Part 2 is the knowledge graph — describe it as a map of real code, not "
         "a database. The point is the fix is informed by how thousands of real "
         "contracts actually handled the same shape of problem.")

# ───────────────────────── Slide 4 — the new idea ─────────────────────────
s = prs.slides.add_slide(BLANK)
bg(s, PAPER)
y = header(s, "The new idea — our contribution",
           "Every fix must pass two tests",
           "Instead of asking a scanner, we compare how the two versions of the "
           "contract actually behave when you run them.")

tw = (CW - Inches(0.45)) / 2
th = Inches(2.34)
tests = [
    ("TEST 1", "Honest users notice nothing",
     "Thousands of random, ordinary inputs go into both versions. Every single "
     "one must give exactly the same result — same outputs, same balances, "
     "same receipts.", MUTED, SOFT),
    ("TEST 2", "The attacker who could rob it, now can't",
     "We write a real attacking contract. It must genuinely steal from the original, "
     "and then genuinely fail against the fixed version.", ACCENT,
     RGBColor(0xFD, 0xF1, 0xEA)),
]
for i, (kick, title, body, col, fill) in enumerate(tests):
    x = M + (tw + Inches(0.45)) * i
    panel(s, x, y, tw, th, fill)
    tfk = box(s, x + Inches(0.42), y + Inches(0.3), tw - Inches(0.8), Inches(0.3))
    para(tfk, kick, 12, col, bold=True, first=True)
    tft = box(s, x + Inches(0.42), y + Inches(0.66), tw - Inches(0.84), Inches(0.5))
    para(tft, title, 20.5, INK, bold=True, first=True, line=1.12)
    tfb = box(s, x + Inches(0.42), y + Inches(1.24), tw - Inches(0.84), Inches(1.0))
    para(tfb, body, 14.5, MUTED, first=True, line=1.32)

by = y + th + Inches(0.30)
rule(s, by)
tf = box(s, M, by + Inches(0.28), CW, Inches(1.4))
rich(tf, [("The second test is what nobody else does.", INK, True)], 21, first=True)
rich(tf, [("Without it, ", MUTED, False),
          ("deleting a function counts as a “fix”", INK, True),
          (" — the scanner is happy, nothing obvious broke, and nothing at all "
           "has been proven. We only ever claim a repair when we have watched the "
           "theft happen and then watched it stop.", MUTED, False)],
     16, space_before=10, line=1.4)

notes(s, "This is the slide to spend the most time on. Test 2 is the thesis. "
         "The formal version is the existential half of conditional equivalence, "
         "but do not say that unless she asks for the formal statement.")

# ───────────────────────── Slide 5 — results ─────────────────────────
s = prs.slides.add_slide(BLANK)
bg(s, PAPER)
y = header(s, "Where it stands",
           "Tested on 143 real contracts that were actually hacked")

nums = [("143", "real hacked\ncontracts tested"),
        ("63", "repairs verified\nby watching the attack fail"),
        ("590", "automated tests,\nall passing")]
nw = (CW - Inches(0.5)) / 3
for i, (num, label) in enumerate(nums):
    x = M + (nw + Inches(0.25)) * i
    panel(s, x, y, nw, Inches(1.32))
    tfn = box(s, x + Inches(0.38), y + Inches(0.22), nw - Inches(0.6), Inches(0.6))
    para(tfn, num, 38, ACCENT if i == 1 else INK, bold=True, first=True, line=1.0)
    tfl = box(s, x + Inches(0.38), y + Inches(0.82), nw - Inches(0.6), Inches(0.5))
    for j, line in enumerate(label.split("\n")):
        para(tfl, line, 13, MUTED, first=(j == 0), line=1.25)

ky = y + Inches(1.62)
tf = box(s, M, ky, CW, Inches(1.1))
rich(tf, [("The headline result. ", INK, True),
          ("When we switch our own check off and accept fixes the way every existing "
           "tool does, the system ships ", MUTED, False),
          ("13 bad fixes", ACCENT, True),
          (". Ten of those look perfect to every existing tool — and the "
           "attacker still empties the contract.", MUTED, False)],
     16.5, first=True, line=1.4)

rule(s, ky + Inches(0.92))

tf = box(s, M, ky + Inches(1.18), CW, Inches(1.6))
para(tf, "What is still to do — and we say so openly", 17, INK, bold=True, first=True)
for i, (lead, rest) in enumerate([
    ("Reaching more bugs. ",
     "Sometimes our attacker cannot break into the original contract at all. "
     "Then we record “undecided” — never “fixed.” This is the "
     "biggest remaining gap."),
    ("Learning from its own mistakes. ",
     "The part that is meant to stop repeating failed strategies is switched off; "
     "it currently over-corrects."),
    ("Two bug types have no repair written yet. ",
     "Declared scope, not a hidden hole."),
]):
    rich(tf, [(lead, INK, True), (rest, MUTED, False)], 14.5,
         space_before=11 if i == 0 else 8, line=1.3)

notes(s, "Close on the honesty. The gaps are measured and written down rather than "
         "hidden — that is the strongest position to be in at a review. "
         "Offer the live demo: localhost:8000, pick a contract, ~90 seconds.")

out = str(pathlib.Path(__file__).with_name("SolSmith-review.pptx"))
prs.save(out)
print("wrote", out, len(prs.slides.__iter__.__self__._sldIdLst), "slides")
