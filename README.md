# SEC Auction

SEC Auction helps researchers reconstruct takeover auctions from SEC merger proxies and tender offer filings. It records who entered, what each bidder offered, and how the seller narrowed the field. Each event in the **deal ledger** carries a quotation and page reference so a reviewer can trace the result back to the filing.

## How many bidders competed for Datalink?

Four strategic buyers and five financial sponsors submitted **nine new proposals**. But when Datalink’s board met on July 27, 2016, it also considered an offer that Party A had made in March. That detail sits in a parenthesis in the [proxy statement](raw_filing/datalink_2016-11-29_DEFM14A.htm#L3305-L3314).

The [decision log](_dev/alignment_sprint/DECISIONS.md#cases) therefore records **ten first-round bidders**. Five advanced. Counting only the new submissions would understate the competition among buyers at that meeting.

### Check the evidence

Run this from the repository root with Python 3. It needs no packages, network access or API key.

```sh
python3 - <<'PY'
import csv
from html import unescape
from pathlib import Path

proxy = Path("raw_filing/datalink_2016-11-29_DEFM14A.htm")
text = " ".join(unescape(proxy.read_text(encoding="utf-8")).split())
start = text.index("Four strategic parties")
print(text[start:text.index(".", start) + 1])

with open("_dev/alignment_sprint/answer_key.csv", encoding="utf-8", newline="") as f:
    for row in csv.DictReader(f):
        if row["deal"] == "datalink" and row["item"] in {"First-round bidders", "Advanced"}:
            print(row["item"], row["key"])
PY
```

The filing sentence should be followed by `First-round bidders 10` and `Advanced 5`. These are the reviewed answers stored in the key.

## From a filing to research data

1. **Read.** A reader, human or model, gets one filing, the [guide](SEC_Deal_Ledger_Extraction_Instruction.md) and the [ledger format](_dev/tools/auction/format.py), and nothing else. It records what happened as dated events, each with a quotation and page.
2. **Check.** The [checks](_dev/tools/auction/check.py) find each quotation in the filing and look for contradictions, such as a bidder that leaves without having entered. A matching quotation still needs a person to judge what it shows.
3. **Work out what follows.** The [calculations](_dev/tools/auction/derive.py) count who was in at each moment, decide which offers the seller could have signed and give a range for each loser's value.
4. **Build the tables.** The [data build](_dev/tools/auction/store.py) writes one SQLite database and its CSV files.
5. **Audit.** On the [site](_dev/tools/cockpit/server.py), a person reads the filing with the ledger in its margin, fixes what is wrong and signs off. Every version is kept.

The [answer key](_dev/alignment_sprint/answer_key.csv) has nine questions on each of 16 deals, answered from the filings. Use it only after a reading. The [decisions log](_dev/alignment_sprint/DECISIONS.md) explains how the rules came out in each deal.

## Use the tools

They need Python 3.12. Run them from the repository root.

```sh
python3 -m pip install -r _dev/tools/requirements.txt
python3 _dev/tools/batch.py --out _dev/runs/first --deals datalink --dry-run
```

The dry run checks the inputs and estimates the cost. Replace `--dry-run` with `--approve-paid --max-cost-usd 10` to read the filing with Claude, which runs in a sandbox on Linux and needs a login. Then build the tables:

```sh
PYTHONPATH=_dev/tools python3 -m auction.store _dev/runs/first/ledgers/r1 data
```

To audit those ledgers on your own machine, bring them in and open the address it prints:

```sh
PYTHONPATH=_dev/tools python3 -m cockpit.ledgers audit.sqlite import _dev/runs/first/ledgers/r1/*.json
python3 _dev/tools/cockpit/server.py --database audit.sqlite --as austin
```

`python3 -m cockpit.ledgers audit.sqlite export FOLDER` writes out the ledgers that are signed off.

The [manifest](raw_filing/MANIFEST.csv) lists the eight filings included here. `_dev/tools/fetch_filing.py` gets others from the SEC. No finished ledgers are included. Please open pull requests against `extraction-v2`.

## License

The [MIT License](LICENSE) covers only Austin (Junyu) Li’s original software in this repository and this README.

Research materials fall outside this grant. They include the extraction guide, decision notes, answer key, datasets, workbooks and SEC filings. Third-party code, fonts and other assets, including those bundled with the frontend, retain their own terms.
