# Status

Dated snapshot: **30 November 2026**. Keep this file short and current; detailed history lives in Git commits and the off-checkout archive (`~/work/results/sec-auction/`).

## Current baseline

- **Instruction:** [SEC_Deal_Ledger_Extraction_Instruction.md](../SEC_Deal_Ledger_Extraction_Instruction.md) — **v1.2** (Version 1 approved 28 Sep 2026; amended 8, 9, 12, and 14 Oct 2026; 397 lines, 9,139 words, SHA-256 `d85324faacec60e9315f84e4a3d79251c6c4af7b00cbb37786be0ac2d0fff834`). Published as the cockpit default (`8cd20cbce6b0`) on 14 Oct 2026.
- **Live cockpit:** `https://lines.dealextract.org` running from detached worktree `~/work/Projects/ledger-live` at commit `fffa65a` (`extraction-v2`, PR #24). Nightly backups go to `~/backups/ledger-live/`. Access requires verified Cloudflare Access tokens including loopback (`COCKPIT_REQUIRE_ACCESS=1`).
- **Live cockpit inventory** (30 Nov 2026 03:30 UTC backup): **32 listed deals** (12 initial + 20 added 20 Oct; Meredith delisted 10 Oct), **56 listed originals**, all 32 working copies on Opus 5.5 high / v1.2 (**8 checker errors, 64 warnings**; 0 saved human edits, comments, or explicit review decisions — the 12 "In review" badges are artifacts of automated rebases). Repository `extraction/` is empty; `raw_filing/` holds 8 verified filings; `ref/seed.csv` holds 389 distinct deals (368 `ok`, 21 `review`).
- **Open branches / PRs:** PR #25 (`support-standard-tier-20261123`, `253c6ee`) adds standard Codex tier + Antigravity CLI/host fixes (not yet merged or deployed).

## Open work (clean-slate roadmap)

- **Phase 2 (code & data safety before new extractions):** Fix `derive_analysis.py` participation/parsing bugs (`Admit` entry, `"less …"` cohort double-subtraction on Micronetics, `Bidding group changed`, `Stock %` Note regex, `"merger-of-equals"`, `"some"` count); fix `check_lean.py` E8 `Sort date` contradiction, `COHORT_WHO_RE` false positives, missing NDA/exit `Count` checks, and 5-sheet export handling; fix cockpit traps (preserve workbook on checker/import failure, UUID version IDs, pin checked/exported filing hash, remove idle Codex ping, fix `Rows affected` narrative erasure, fix 4 frontend/backend contract bugs, fix `GET /api/deals` scaling); unify model/effort/tier registry and RDSS vs repo filing storage contract.
- **Phase 3 (instruction simplification, pending Austin's sign-off):** Prune redundant and deal-specific clauses in `SEC_Deal_Ledger_Extraction_Instruction.md`, align unused event labels/fields with estimation needs, and decide whether to add a `Bidders` roster sheet.
- **Open substantive & estimation items:**
  - Open filing readings (no single rule forced): Datalink A 29 Mar range vs CVR, Synacor H 2 Nov, PetSmart Bidder 3 exit, Kraton post-publicity signer, Datalink A 18 Jul due date.
  - Estimation switches in `derive_analysis.py` (all `default: None`, compare as robustness checks): primary Formality (`T0` recorded, `T1` Formal & not Heavy, `T1u` Formal & None/Light, `T2` Formal unless range/bound, `T3` Formal in final round), inferred exits (dropouts vs censored), inferred counts (included vs sensitivity check).
  - Deferred: price-normalization / EV-to-equity inputs, stock-price path, regulatory risk and Heavy.

## Settled rulings

All Version 1 coding rulings and amendment rationales live in [DECISIONS.md](alignment_sprint/DECISIONS.md). Do not reopen settled rulings without new multi-deal evidence.

## Historical archive pointers

Superseded sprint, review, and experiment artifacts were removed from `HEAD` on 30 Nov 2026 and remain permanently in Git history (non-tracked run summaries/workbooks and the 29 Nov architecture audit are archived under `~/work/results/sec-auction/`):

| Archive | Git commit | Contents |
|---|---|---|
| Alignment sprint drafts, evidence, build reports, `CHANGE_MAP.md`, `ROUND_MAP.md` | `208cc7a` | September Version 1 build & review trail (`DECISIONS.md` and `SWITCHOVER.md` remain in `HEAD`). |
| Initial v0 audit against Alex's notes (`_dev/ALEX_ALIGNMENT.md`) | `f859579` | Pre-Version 1 reconciliation against v0 instruction. |
| 9 Oct review packet (`_dev/reviews/2026-10-09/`) | `b809411` | Alex comparison outputs, voice alignment, technical findings. |
| Sep 2026 model comparison (`_dev/model_comparison_2026-09/`) | `cd111de` | 16 workbooks & grader verdicts (Imprivata, sTec). |
| 12 Oct 3-model comparison (`_dev/model_comparison_2026-10-12/`) | `91de8bb` | 9 xhigh runs (Astra, Sol 6.1, Opus 5.5), adjudicated findings & receipts. |
| 12 Oct Astra batch & fast-parallel receipts (`_dev/astra_batch_2026-10-12/`, `_dev/cockpit_fast_parallel_2026-10-12/`) | `76a5c4b`, `0e12f2a` | 12 Astra Fast replacement receipts and parallel-limit verification. |
