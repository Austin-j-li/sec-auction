# Status

Dated snapshot: **2 December 2026**. Keep this file short and current; detailed history lives in Git commits and the off-checkout archive (`~/work/results/sec-auction/`).

## Current baseline

- **Instruction:** [SEC_Deal_Ledger_Extraction_Instruction.md](../SEC_Deal_Ledger_Extraction_Instruction.md) — **v1.3** (248 lines, 5,881 `wc -w`, SHA-256 `dbaaa3dc3a32302b3c3ab1b246d7c4f8026ec6de9346f6b6c82dac7821a5b144`; plain-English rewrite of v1.2 plus 2 Dec 3-line general clarifications, keeping 100% Version 1 four-sheet/29-column compatibility and all 5 condition sub-columns). Live cockpit default remains **v1.2** (`8cd20cbce6b0`, SHA-256 `d85324fa…0fff834`) until Austin publishes v1.3.
- **Live cockpit:** `https://lines.dealextract.org` running from detached worktree `~/work/Projects/ledger-live` at commit `1a4687e` (`extraction-v2`, PR #31 deployed 2 Dec 2026). Access requires verified Cloudflare Access tokens including loopback (`COCKPIT_REQUIRE_ACCESS=1`). Backups and release snapshots now write to `~/work/backups/ledger-live/` (313 GiB free) with RDSS symlink verification and `KEEP_RELEASES=5` pruning.
- **Live cockpit inventory** (1 Dec 2026 pre-release backup): **32 listed deals** (12 initial + 20 added 20 Oct; Meredith delisted 10 Oct), **56 listed originals**, all 32 working copies on Opus 5.5 high / v1.2 (**7 errors, 13 warnings** under the Phase 3 checker, down from 41 warnings; 0 saved human edits, comments, or explicit review decisions). Repository `extraction/` is empty; `raw_filing/` holds 8 verified filings; `ref/seed.csv` holds 389 distinct deals (368 `ok`, 21 `review`).

## Open work (clean-slate roadmap)

- **Publish v1.3 (this branch):** Merge the 3-line general v1.3 clarification (partial-only non-entry rows, target-side `Other material event` `Count`, affirmative `Financing` override alignment with `DECISIONS.md:281`) and publish **v1.3** as default in `https://lines.dealextract.org/instructions`.
- **Two-deal dual-model hands-on check (next):** Unsealed `v13-eval-2026-12-01` (Kraton & Synacor, high effort across GPT-6.2-Sol, Gemini 4 Neon, and Claude Opus 5.5) showed 0 quote/price/date errors across all 465 rows and complementary error profiles across providers. Next: extract 2 test deals with a dual-model pair under v1.3 for Austin's manual review, then run a 15–20 untouched-deal pilot before scaling to the 368 `ok` filings on RDSS.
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
