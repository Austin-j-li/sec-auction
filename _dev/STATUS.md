# Status

Dated snapshot: **2 December 2026**. Keep this file short and current; detailed history lives in Git commits and the off-checkout archive (`~/work/results/sec-auction/`).

## Current baseline

- **Instruction:** [SEC_Deal_Ledger_Extraction_Instruction.md](../SEC_Deal_Ledger_Extraction_Instruction.md) — **v1.3** (248 lines, 5,365 words / 5,844 `wc -w`, SHA-256 `c7a4bcb59b5a51685034f85a5d4e3d3b1434d4649cd5645d5e5f9c1315fd8989`; plain-English rewrite of v1.2 keeping 100% Version 1 four-sheet/29-column compatibility and all 5 condition sub-columns). Live cockpit default remains **v1.2** (`8cd20cbce6b0`, SHA-256 `d85324fa…0fff834`) until Austin publishes v1.3.
- **Live cockpit:** `https://lines.dealextract.org` running from detached worktree `~/work/Projects/ledger-live` at commit `f21b8ad` (`extraction-v2`, PR #30: Phases 2A + 2B + 3 + review-queue priority triage). Access requires verified Cloudflare Access tokens including loopback (`COCKPIT_REQUIRE_ACCESS=1`). Default backup root moves off `/` to `~/work/backups/ledger-live/` (with RDSS symlink verification instead of HTML re-copying and `KEEP_RELEASES=5` pruning) on the next release.
- **Live cockpit inventory** (1 Dec 2026 pre-release backup): **32 listed deals** (12 initial + 20 added 20 Oct; Meredith delisted 10 Oct), **56 listed originals**, all 32 working copies on Opus 5.5 high / v1.2 (**7 errors, 13 warnings** under the Phase 3 checker, down from 41 warnings; 0 saved human edits, comments, or explicit review decisions). Repository `extraction/` is empty; `raw_filing/` holds 8 verified filings; `ref/seed.csv` holds 389 distinct deals (368 `ok`, 21 `review`).

## Open work (clean-slate roadmap)

- **Pipeline hardening & 389-deal scale-up (this branch, pending Austin's merge & release):** Fixed `derive_analysis.py` / `schema.py` state-machine and parser bugs (group-change merges/splits + `Same as #n` ancestors, per-process `partial_only_parties`, unbounded-exit `live_lo` floor, underflow clamp/alerts, closed-cohort retirement & late-contact preservation, unclosed `scope_uncertain` detection, pre-signing zero-live bid check, qualified-residual bounds, semicolon due dates, v1.3 `auction_screen`, soft `who_was_in < live_open_lo` warning, pairwise `--compare`, and multi-workbook stacking); unified `review_list.py` with non-overlapping `derive()` reconciliation items; fixed `workspace.py:compare()` to align by `(Event, Who, Sort date)` + quote; moved backups off `/` with RDSS dedup and release pruning; unified nested RDSS ingestion (`fetch_filing.py` + `deals.py register-seed`), per-`(user, provider)` worker caps + `usage_limit` cooldown/requeue, `runs.py enqueue`, `Overview.jsx` search/filter, and `export_repo.py --manifest-only`.
- **Publish v1.3 & small wording patch (awaiting Austin's approval):** Review the proposed ~5-line general v1.3 clarification (partial-only non-entry rows, `Other material event` `Count`, optional `Financing` override alignment) and publish **v1.3** as default in `https://lines.dealextract.org/instructions`.
- **Next checks (before scaling to 389 deals):** Complete blind grading of v1.3 vs v1.2, then audit ~15–20 untouched deals from the remaining 357 filings to measure real error rates (including silent errors).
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
