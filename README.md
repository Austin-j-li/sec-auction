# SEC Auction

SEC Auction helps researchers reconstruct takeover auctions from SEC merger proxies and tender offer filings. It records who entered, what each bidder offered, and how the seller narrowed the field. Each event in the **deal ledger** carries a quotation and page reference so a reviewer can trace the result back to the filing.

## Why a careful reading matters

When Datalink's board met on July 27, 2016, its banker presented nine initial proposals, from four strategic parties and five financial sponsors. A parenthesis in the [proxy statement](raw_filing/datalink_2016-11-29_DEFM14A.htm) adds that Party A had already made an offer in March. We count ten bidders in that round, not nine.

## From a filing to research data

1. **Read.** A model gets one filing, the [guide](SEC_Deal_Ledger_Extraction_Instruction.md) and the [ledger format](_dev/tools/auction/format.py), and nothing else. It records who came in, what each bidder offered, whom the seller kept and how each bidder went, with a quotation and page for every event. The [checks](_dev/tools/auction/check.py) find each quotation in the filing and see that everyone who came in is accounted for.
2. **Compare.** A second model reads the same deal on its own. The [batch](_dev/tools/batch.py) marks the deals where it arrives at another headline number.
3. **Check a sample.** On the [site](_dev/tools/cockpit/server.py), a person checks deals drawn at random, entry by entry. That gives the error rate. If a mistake keeps coming back, the guide changes and every deal is read again.
4. **Build the data.** The [tables](_dev/tools/auction/tables.py) count bidders by type, rounds, offers and exits. The [data build](_dev/tools/auction/store.py) writes them to one SQLite database and its CSV files.

The [decisions log](_dev/alignment_sprint/DECISIONS.md) says what the program concludes and what it leaves to the estimation.

## Use the tools

They need Python 3.12. Run them from the repository root.

```sh
python3 -m pip install -r _dev/tools/requirements.txt
python3 _dev/tools/batch.py --out _dev/runs/first --deals datalink
```

This checks the inputs and estimates the cost. Add `--max-cost-usd 2` to read the filing. The models run in a sandbox on Linux and need a Claude and a ChatGPT login.

To audit the ledgers on your own machine, bring them in and open the address it prints:

```sh
PYTHONPATH=_dev/tools python3 -m cockpit.ledgers audit.sqlite import _dev/runs/first/ledgers/*.json --spot 1
python3 _dev/tools/cockpit/server.py --database audit.sqlite --as austin
```

`--spot` is the share of deals, chosen at random, that a person checks. `python3 -m cockpit.ledgers audit.sqlite report` shows the error rate. Then write out the ledgers as they now stand and build the tables from them:

```sh
PYTHONPATH=_dev/tools python3 -m cockpit.ledgers audit.sqlite export ledgers
PYTHONPATH=_dev/tools python3 -m auction.store ledgers data
```

## Read the data

There is one CSV file for each table: `sales`, `rounds`, `offers`, `exits`, `bidders`, `advisers` and `events`, which holds every entry in order with its quotation. Two ready-made samples cover the auctions: `formal_prices` and `loser_values`. In all of them:

- Names ending in `_low` and `_high` are bounds. An empty `_high` has no upper limit. `opened`, `started` and `signed` give the earliest possible day.
- `value_low` and `value_high` bound what a loser would have paid in the main reading. `value_low` is filled only if a formal price still stood when the bidder lost, because an informal price can be cheap talk. `last_low`, `last_high`, `limit_said` and `reason` are what they rest on.
- `still_open` lists the needs a bidder has stated and not yet met. `conditionality` sums them up as heavy, light or none.
- `live_low` and `live_high` count the bidders still in on the day an offer was made, including its own. A rival is in until the day it goes, even if the seller had already turned to one bidder. To see whom the seller asked in a round, use `asked_low` in `rounds`.
- `new_price` marks a price the bidder had not named before in this sale, and `first_formal` the first time it was formal. A bidder that goes back to an earlier price adds none.
- `started_by` is the side that took the first step the filing attributes to anyone. It is empty if the filing never says.
- `last_exit` is 1 for the exit that counts, if a bidder left and came back. `last_sale` marks the sale that was signed.

The [manifest](raw_filing/MANIFEST.csv) lists the eight filings included here. `_dev/tools/fetch_filing.py` gets others from the SEC. No finished ledgers are included. Please open pull requests against `extraction-v2`.

## License

The [MIT License](LICENSE) covers only Austin (Junyu) Li’s original software in this repository and this README.

Research materials fall outside this grant. They include the extraction guide, decision notes, datasets, workbooks and SEC filings. Third-party code, fonts and other assets, including those bundled with the frontend, retain their own terms.
