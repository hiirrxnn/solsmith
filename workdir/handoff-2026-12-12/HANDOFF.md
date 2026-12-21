# SolSmith handoff — 2026-12-12, 22:40

The previous session stopped every run at the user's request. **Nothing is running.**
Everything a new session needs is in this folder. The scripts were copied from that
session's temporary scratchpad, which a reboot clears.

Context, if this machine's Claude memory is shared: `MEMORY.md`, above all
`solsmith-journal-campaign.md` (the seventeen oracle defects and their branches). Also read
`solsmith-long-run-discipline.md`, `solsmith-llm-quota-budget.md` and `rosetta-bash-trap.md`.
The full previous transcript, which is very large (search it with python), is
`~/.claude/projects/-Users-hiirrxnn-Desktop-solsmith/eecf97e9-3c1b-4a49-ab65-c576ec4cb96f.jsonl`.

## Rules that bite

- The Mac is an 8 GB M1. The previous session ran the campaign and one chain side by side
  (load 30–50); don't run more than that.
- Start repo scripts with `/bin/zsh` or `/bin/bash`, never plain `bash`. Homebrew's Intel bash
  breaks the arm64 Python wheels.
- Put `~/Desktop/solsmith/.venv/bin` on PATH, because Slither shells out to `solc` by name.
- Never edit `solsmith/**` or `scripts/run_corpus.py` in a checkout whose run is active. They
  make up the pipeline digest, and a mixed digest destroys the artefact set. Never edit a
  running script; write a new one.
- Measured numbers come only from `scripts/journal_numbers.py` macros. Never hand-edit them,
  and never invent numbers or citations.
- Only free LLM tiers; the user will not pay. Never commit `.env*`. Commit locally freely, with
  the Co-Authored-By trailer. Never push, and never merge any branch into `main`, without
  asking.
- Stay on the repair side: no LLM-written attacker code (a safety classifier stopped that
  once). The template actors stay fixed.
- Paper commits are gated on tectonic:
  `cd docs/journal && B=<tmp>/jb && mkdir -p $B && /opt/homebrew/bin/tectonic -X compile main.tex --keep-logs --outdir $B > $B/out.txt 2>&1 && ! grep -qE "^!|Undefined control" $B/main.log && cp $B/main.pdf main.pdf`,
  then `git add` and commit. Never chain the gate with `;`.

## 1. Journal campaign: `~/Desktop/solsmith-journal`, branch `journal`, pipeline e6066895

- Killed during `wild-rules`, at 935 of 1000 rows. `run_corpus` checkpoints atomically after
  every contract, and the JSON reads fine.
- Resume (idempotent; `--plan` shows what is left):
  `cd ~/Desktop/solsmith-journal && nohup caffeinate -is ~/Desktop/solsmith/.venv/bin/python scripts/journal_campaign.py >> workdir/journal/campaign-launch.log 2>&1 &`
- **Uncommitted** (safe to commit while the campaign runs; `scripts/journal_numbers.py` is not
  in the digest):
  - the `ctorOogSfOf` macro in `scripts/journal_numbers.py`;
  - its test in `tests/test_journal_scripts.py` (48 pass);
  - the regenerated `docs/journal/numbers.tex`.

  Run the tectonic gate, then commit.
- Last commit: `cfc5de3`, which counts the rounds whose harness could not pay for its own
  deployment (`ctorOog*`).

## 2. World chain: `~/Desktop/solsmith-world`, branch `world` @ 4555542, digest a206cead9b3d8048

- Script: `world-chain3.sh`. Its log so far is `world-chain3.out.txt`.
- Gates 1–7 all passed, and round 0 finished at 21:28. It was killed during **RQ0**
  (`oracle_on_patches.py`).
- Remaining steps: RQ0, fee mutants, gambit mutants, the shipped arms, the tx.origin
  rewrite, the TTC/YFT rule library, …, `world chain done`.
- Before rerunning:
  - set `S=` to this folder (it uses `$S/selfaddr/*` and `$S/rejudge_arm.py`);
  - remove the steps already done, or confirm that each one resumes. `self_check.py` resumes
    on the same digest; the other scripts have not been checked.
- Afterwards, in the journal checkout:
  1. `collect_reach.py --from ~/Desktop/solsmith-world --into world`, then `journal_numbers.py`.
  2. Merge `paper-13-15.tex` into `docs/journal/main.tex`. It covers defects 13–15 and the
     paragraph on the shipped patches judged again.
  3. Recount the defects near lines 102, 858 and 1191.
  4. Run the tectonic gate and commit.

## 3. Wider controls: `~/Desktop/solsmith-wider` @ 4555542

- Script: `wider-controls2.sh`. Log: `wider-controls2.out.txt`.
- Done:
  - self-check, modern sample: 140 upheld, 7 undecided, 1 excluded, 2 timeouts;
  - self-check, wild sample: 144 upheld, 5 undecided, 1 excluded;
  - pad-check, modern sample: 142 upheld, 7 undecided, 1 excluded.
- Killed during the pad-check on the wild sample.
- Rerun the whole script with `S=` pointed at this folder; finished rows resume. Then
  `collect_reach --into wider`.
- `self_check` writes `n` from the current `--only`, so always retry with the original list.

## 4. Branch `calls`: `~/Desktop/solsmith-calls`, off world 4555542. ALL UNCOMMITTED.

It contains:
- the 16th defect (calls to other accounts never compared);
- the 17th (the lock-out probe passed every array empty);
- the rule `_pull_over_push` now pays first;
- two cost fixes:
  - a per-test recording budget, `SENT_BUDGET` = 256 MB, kept in the process environment;
  - the `may_call` gate: a test records only where the function on either side may make a
    call.

**Full suite: 9 FAILED, 1239 passed, 12 skipped** (`calls-suite3.txt`).
- All 9 are in `tests/test_oracle_dex.py`, each with `KeyError: 'rec'`.
- Cause: the gate changed the templates to `_flowStart({rec});`, but the DEX tests'
  templates are filled without `rec`.
- Fix: pass `rec=_rec(e)` wherever the DEX test templates are formatted. Rerun that file,
  then the full suite (about 30 min):
  `cd ~/Desktop/solsmith-calls && PATH=~/Desktop/solsmith/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 python -m pytest -q tests/`
- Then check that EtherGet, BoredLion and Parity still match the CPU figures below. The DEX
  fix should not change them.

CPU seconds (user+sys, `self_check --jobs 1`; all three upheld). The raw files are in
`perf/`.

| Contract | world | calls before the gate | calls gated |
|---|---|---|---|
| EtherGet | 442 | 860, and its self-check timed out at 1500 s | 427 |
| BoredLion | 292 | 446 | 317 |
| Parity WalletLibrary | 453 | 661 | 495 |

The machine's load was 30–40, so quote ratios, not seconds.

When the suite is green:
1. Run `/usr/bin/python3 calls-docfix2.py` (it adds a line to `patcher.py`'s docstring).
2. Run ruff. Compare against HEAD, because some lint findings predate the branch.
3. Commit on `calls`.
4. Run `calls-chain.sh` only **after the world chain is done**. Its lines 14–15 wait on the
   old session's task file (`bqx365jw0.output`); replace that wait.
5. Afterwards:
   - `collect_reach --from ~/Desktop/solsmith-calls --into calls`, then `journal_numbers`;
   - merge `paper-16-17.tex` (defects 16–17 and the recording cost);
   - recount the defects to 17;
   - count the rows that became undecided because of the +5.9 KB per harness chunk (see
     section 6).

## 5. Shipped patches judged again: `~/Desktop/solsmith-shipped` @ 4555542

- When `wild-rules` is final, rerun `rejudge_arm.py` (it resumes on the same digest) for the
  new real-world shipped rows. Then `collect_reach --into shipped`.
- Known result: TokenDistribute is a real refutation. Its cache rule is deliberately unsafe,
  as the paper says.
- 4 SolidiFI rows are undecided only because the harness could not deploy
  (`undecided4.json`).

## 6. Next: the harness deployment limit (new branch `deposit`, off `calls` once committed)

**The problem:**
- The harness embeds both contracts' creation code and every actor's.
- It is deployed in the 30M block, at about 216 gas a byte (200 for the deposit plus the
  calldata).
- Past about 140 KB, forge reports `constructor() EvmError: OutOfGas`, and the round is
  inconclusive.

**What it costs in the campaign** (`ctorOog*` macros):
- 82 of the 1,877 rounds rejected on 25 SolidiFI files, in the rule-library arm. None of
  those files was repaired.
- 135† rounds over every arm.
- 4 of the 132 SolidiFI shipped patches are undecided for this reason alone.

**Measured** (`deposit-ep2.txt`): ExclusivePlatform, full three-pattern plan, `calls` code:

| Harness | Size | Deposit plus calldata |
|---|---|---|
| chunk 16 | 167.6 KB | about 36M, over |
| chunk 4 (smallest fallback) | 140.8 KB | about 30.4M, over |
| chunk 4 without the two creation codes | 103.3 KB | about 22.3M, fits |

These sizes are a lower bound. `deposit-chunks2.py` passed no Slither findings, so it rendered
fewer adversarial tests than a real round does. Re-measure through `optimise._verify` with
`keep=True` before relying on the margin.

**Fix:**
- In the setUp of `_BYTECODE_STRICT` and `_BYTECODE_CONDITIONAL`
  (`solsmith/verify/harness_gen.py`), read the two creation codes from files written beside
  the harness: `vm.parseBytes(vm.readFile(...))`. That needs
  `fs_permissions = [{ access = "read", path = "./test/solsmith" }]` in
  `scaffold.FOUNDRY_TOML`. This replaces `bytes constant ORIG_CODE` / `PATCHED_CODE`.
- Keep the constants in the halmos twin (`check_contract`); forge never deploys it.
- Test gas is unchanged, since `CALL_GAS` still caps each call.
- Rejected alternative: raising `gas_limit` to 60M. It changes every test's budget and the
  actors' attack gas.

**Measure it:**
- the rule library on the 25 files;
- self-checks of those originals, which must stay upheld;
- the 4 shipped patches judged again.

## 7. Paper drafts not yet in `main.tex`

- `paper-13-15.tex` needs the world macros. `paper-16-17.tex` needs the calls macros
  (`pop*`, `popHeists*`, `*CallsVsWorld*`, `shipCalls*`). Their `%` comments list the trace
  facts behind each claim.
- The threats paragraph "What the harness cannot deploy" (`main.tex`, about line 1041) can
  take the `ctorOog*` macros now.

## Still for the user

Author information, the Zenodo DOI and the campaign end date.
