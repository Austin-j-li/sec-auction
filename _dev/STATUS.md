# Status

Dated snapshot: **1 December 2026**. Keep this file short and current; detailed history lives in Git commits and the off-checkout archive (`~/work/results/sec-auction/`).

## Current baseline

- **Instruction:** [SEC_Deal_Ledger_Extraction_Instruction.md](../SEC_Deal_Ledger_Extraction_Instruction.md) — **v1.3** (248 lines, 5,365 words / 5,844 `wc -w`, SHA-256 `c7a4bcb59b5a51685034f85a5d4e3d3b1434d4649cd5645d5e5f9c1315fd8989`; plain-English rewrite of v1.2 keeping 100% Version 1 four-sheet/29-column compatibility and all 5 condition sub-columns). Live cockpit default remains **v1.2** (`8cd20cbce6b0`, SHA-256 `d85324fa…0fff834`) until Austin publishes v1.3.
- **Live cockpit:** `https://lines.dealextract.org` running from detached worktree `~/work/Projects/ledger-live` at commit `2504f13` (`extraction-v2`, PR #29: Phases 2A + 2B + 3). Nightly backups go to `~/backups/ledger-live/`. Access requires verified Cloudflare Access tokens including loopback (`COCKPIT_REQUIRE_ACCESS=1`).
- **Live cockpit inventory** (1 Dec 2026 pre-release backup): **32 listed deals** (12 initial + 20 added 20 Oct; Meredith delisted 10 Oct), **56 listed originals**, all 32 working copies on Opus 5.5 high / v1.2 (**7 errors, 13 warnings** under the Phase 3 checker, down from 41 warnings; 0 saved human edits, comments, or explicit review decisions). Repository `extraction/` is empty; `raw_filing/` holds 8 verified filings; `ref/seed.csv` holds 389 distinct deals (368 `ok`, 21 `review`).

## Open work (clean-slate roadmap)

- **Publish v1.3 & cockpit review triage:** Publish **v1.3** as default in `https://lines.dealextract.org/instructions`; deploy review-queue priority triage (`review_list.py` + Review tab hiding lower-impact flags behind a toggle by default, cutting the active review queue across the 32 deals from 440 → 248 items).
- **Next checks (before scaling to 389 deals):** Re-extract 1–2 deals under **v1.3** for side-by-side manual comparison against **v1.2**, then audit ~15–20 untouched deals from the remaining 357 filings to measure real error rates (including silent errors).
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
