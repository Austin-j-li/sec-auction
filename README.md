# SEC Deal-Ledger Project

Research repository for Austin Li and Alex Gorbenko on informal and formal bidding in takeover auctions. Each deal's "Background of the Merger" (or "Background of the Offer") section from its SEC merger filing is converted into a four-sheet Excel deal ledger recording live bidder counts, bidding rounds, formality, conditions, and bid prices.

## Workbook sheets

Defined in [SEC_Deal_Ledger_Extraction_Instruction.md](SEC_Deal_Ledger_Extraction_Instruction.md):
- **Deal ledger** — chronological substantive events, process/round markers, prices, formality, conditions, and verbatim filing quotes.
- **Rounds** — one row per bidding round (opening, admissions, due dates, bids received, finality, and outcome).
- **Questions** — up to five open coding questions (plus the required process-count question outside that cap) and uncapped Review (`R`) items for human checking.
- **Deal facts** — deal-level metadata (parties, price, initiation, advisers, auction screen, and short process account).

## Repository layout

| Path | Purpose |
|---|---|
| [SEC_Deal_Ledger_Extraction_Instruction.md](SEC_Deal_Ledger_Extraction_Instruction.md) | Active extraction instruction. |
| [`raw_filing/`](raw_filing/) | EDGAR filings fetched into the repository and [MANIFEST.csv](raw_filing/MANIFEST.csv) (source URLs and SHA-256 hashes). |
| `extraction/` | Exported blind extraction workbooks (`<deal>.xlsx`). |
| `ref/` | Alex's collection instructions, voice notes, hand-coded reference workbook (evaluation only), and `seed.csv` (deal metadata). |
| [`_dev/`](_dev/) | Current status, decision log, deployment/cockpit docs, and pipeline/cockpit source code. |

## Where to go next

- **Rules & blind-extraction boundary:** [AGENTS.md](AGENTS.md)
- **Current baseline, live state & open work:** [_dev/STATUS.md](_dev/STATUS.md)
- **Pipeline CLI, sandbox runner & checker:** [_dev/tools/README.md](_dev/tools/README.md)
- **Shared review cockpit:** [_dev/cockpit/README.md](_dev/cockpit/README.md) · [_dev/COCKPIT_APP_SPEC.md](_dev/COCKPIT_APP_SPEC.md)
- **VM & cloud deployment:** [_dev/CLOUD_DEPLOYMENT.md](_dev/CLOUD_DEPLOYMENT.md)
- **Coding rulings & rationale:** [_dev/alignment_sprint/DECISIONS.md](_dev/alignment_sprint/DECISIONS.md)
