"""The audit site: finding a passage, changing a ledger, who may do it and what a sign-off means."""
import hashlib
import json
import re
import shutil
import subprocess
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jwcrypto import jwk, jwt
import pytest

from auction.filing import Filing
from cockpit import access, answers
from cockpit.ledgers import Ledgers, Refused, drawn, highest_rate, report_text
from cockpit.server import PAGE, make_server, setup
from test_auction import day, ev, final, ledger, nda, offer, out, sign

PAGES = """<html><body><h2>Background of the Merger</h2>
<p>On January 2, 2020 Bidder b1 and Bidder b2 signed agreements.</p><p>- 1 -</p>
<div>On January 4, 2020 Bidder b1 offered <b>$1</b>2.00 per share.</div><p>Bidder b2 said its \u201cbest\u201d offer was&nbsp;$11.00.</p>
<table><tr><td>Fee</td><td>$5</td></tr></table><p>2</p><p>1987</p><p>The parties signed.</p><p>3</p></body></html>"""


def quoted(event, quote, page):
    return {**event, "quote": quote, "page": page}


@pytest.fixture
def site(tmp_path):
    """One deal, read by a model: two bidders sign, both offer and b1 wins."""
    doc = ledger(quoted(nda(["b1", "b2"], 1), "Bidder b1 and Bidder b2 signed agreements", "1"),
                 quoted(offer("b1", 12, 3), "Bidder b1 offered $12.00 per share", "2"), quoted(final("b2", 11, 3), 'its "best" offer was $11.00', "2"),
                 quoted(sign(t=20), "The parties signed.", "3"), quoted(out("b2"), "The parties signed.", "3"))
    doc["deal"]["background_pages"] = "1-3"
    filing = tmp_path / "demo.htm"
    filing.write_text(PAGES, encoding="utf-8")
    row = {"file": filing.name, "date_filed": "2021-01-01", "form_type": "DEFM14A", "source_url": "https://www.sec.gov/demo",
           "sha256": hashlib.sha256(filing.read_bytes()).hexdigest()}
    (tmp_path / "demo.json").write_text(json.dumps(doc), encoding="utf-8")
    found = Ledgers(tmp_path / "site.sqlite", {"demo": (filing, row)})
    assert found.add(tmp_path / "demo.json") == "imported"
    return found


def value(shown, key):
    return next(n["value"] for n in shown["numbers"] if n["key"] == key)


def bring(site, tmp_path, doc, share=1.0):
    (tmp_path / "demo.json").write_text(json.dumps(doc), encoding="utf-8")
    return site.add(tmp_path / "demo.json", share)


def check_all(site, who="austin"):
    shown = site.deal("demo")
    for event in shown["doc"]["events"]:
        site.tick("demo", who, shown["n"], event["id"], True)


def messages(site):
    return " | ".join(p.get("question") or p["message"] for p in site.deal("demo")["open"])


AGREED, OFFERED, SIGNED = ("Bidder b1 and Bidder b2 signed agreements", "1"), ("Bidder b1 offered $12.00 per share", "2"), ("The parties signed.", "3")


def test_a_quotation_is_found_on_its_page_however_the_tags_split_it():
    filing = Filing(PAGES.encode())
    first, start, last, end = filing.find("Bidder b1 offered $12.00 per share", "2")
    assert first == last and filing.texts[first][start:end] == "Bidder b1 offered $12.00 per share" and filing.pages[first] == "2"
    assert filing.find('its "best" offer was $11.00') and filing.find("Fee $5") and not filing.find("offered $13.00")
    shown = [p["text"] for p in filing.paragraphs()]
    assert "Fee | $5" in shown and "1987" not in filing.pages and filing.pages[filing.find("The parties signed.")[0]] == "3"
    assert filing.texts[filing.background("1-3")[0]] == "Background of the Merger" and filing.background("40-50") == [0, len(filing.texts) - 1]
    annex = Filing(PAGES.replace("</body>", "<p>Annex</p><p>1</p><p>More</p><p>2</p><p>Last</p><p>3</p></body>").encode())
    assert annex.background("1-3") == filing.background("1-3")


def test_a_change_moves_the_numbers_and_undo_brings_them_back(site):
    before = site.deal("demo")
    assert (value(before, "exits"), before["worth"][0]["value"]) == ("0 left, 1 cut, 0 silent", "11.00 or more")
    left = {"id": "e5", "type": "out", "who": ["b2"], "how": "left", "limit": 11.5, "date": day(3), "quote": 'Bidder b2 said its "best" offer was $11.00', "page": "2"}
    change = {"do": "event", "event": left}
    seen = site.preview("demo", change)
    assert (seen["refused"], value(seen, "exits"), site.deal("demo")["n"]) == ("", "1 left, 0 cut, 0 silent", 0)
    site.save("demo", "austin", 0, change, "It named a limit")
    after = site.deal("demo")
    assert [e["type"] for e in after["doc"]["events"]] == ["enters", "offer", "offer", "out", "signed"]  # after the offer quoted in the same passage
    assert after["worth"][0]["value"] == "up to 11.50" and after["checks"] == {"e5": "austin"} and after["trail"][0]["why"] == "It named a limit"
    site.save("demo", "alex", 1, {"do": "event", "event": {**left, "how": "cut"}})
    site.undo("demo", "alex", 2)
    assert value(site.deal("demo"), "exits") == "1 left, 0 cut, 0 silent" and len(site.deal("demo")["trail"]) == 1
    site.undo("demo", "alex", 3)
    again = site.deal("demo")
    assert again["doc"] == before["doc"] and not again["trail"] and not again["checks"]
    with pytest.raises(Refused, match="no change to undo"):
        site.undo("demo", "alex", 4)


def test_a_new_date_moves_an_event_and_only_a_broken_form_or_quotation_is_refused(site):
    late = {**site.deal("demo")["doc"]["events"][1], "date": day(5)}
    site.save("demo", "austin", 0, {"do": "event", "event": late})
    assert [e["id"] for e in site.deal("demo")["doc"]["events"]] == ["e1", "e3", "e2", "e4", "e5"]
    for broken in ({**late, "quote": "Words the filing lacks"}, {**late, "price": {}}, {**late, "who": ["b9"]}, {k: v for k, v in late.items() if k != "date"}):
        assert site.preview("demo", {"do": "event", "event": broken})["refused"]
        with pytest.raises(Refused):
            site.save("demo", "austin", 1, {"do": "event", "event": broken})
    site.save("demo", "austin", 1, {"do": "delete", "id": "e5"})
    check_all(site)
    with pytest.raises(Refused, match="came in and did not win"):
        site.sign("demo", "austin", 2)


def test_a_late_answer_does_not_pull_a_new_entry_behind_the_next_round(site, tmp_path):
    late = {k: v for k, v in quoted(offer("b2", 11), *OFFERED).items() if k != "date"} | {"when": "by then", "from": day(2), "to": day(8)}
    doc = ledger(quoted(nda(["b1", "b2"]), *AGREED), quoted(ev("round", ["b1", "b2"], 6), *AGREED), late, quoted(sign(), *SIGNED), quoted(out("b2"), *SIGNED))
    bring(site, tmp_path, doc)
    site.save("demo", "austin", 1, {"do": "event", "event": quoted(ev("contacts", t=4, count={"n": 9}), *AGREED)})
    assert [e["type"] for e in site.deal("demo")["doc"]["events"]][:3] == ["enters", "contacts", "round"] and not site.deal("demo")["errors"]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_a_missed_bidder_is_added_in_two_steps_in_either_order(site, order):
    site.save("demo", "austin", 0, {"do": "bidder", "bidder": {"name": "Bidder b3", "type": "financial"}})
    steps = [quoted(nda("b3"), *AGREED), quoted(out("b3", "silent"), *SIGNED)]
    site.save("demo", "austin", 1, {"do": "event", "event": steps[order[0]]})
    assert "Bidder b3" in messages(site)
    site.save("demo", "austin", 2, {"do": "event", "event": steps[order[1]]})
    assert not messages(site) and value(site.deal("demo"), "entered") == "3"


def test_two_missing_exits_are_settled_one_after_the_other(site, tmp_path):
    doc = ledger(quoted(nda(["b1", "b2", "b3"]), *AGREED), quoted(offer("b1", 12), *OFFERED), quoted(sign(), *SIGNED))
    assert bring(site, tmp_path, doc) == "imported, with 1 errors to settle" and "Bidder b2, Bidder b3 came in" in messages(site)
    site.save("demo", "austin", 1, {"do": "event", "event": quoted(out("b2"), *SIGNED)})
    assert "Bidder b3 came in" in messages(site)
    site.save("demo", "austin", 2, {"do": "event", "event": quoted(out("b3"), *SIGNED)})
    assert not messages(site)


def test_an_entry_with_an_unknown_quotation_stands_at_the_top_of_its_page(site, tmp_path):
    doc = site.deal("demo")["doc"]
    doc["events"][2]["quote"] = "Words the filing lacks"
    assert bring(site, tmp_path, doc) == "imported, with 1 errors to settle"
    shown, texts = site.deal("demo"), {p["i"]: p for p in site.filing("demo").paragraphs()}
    at = shown["at"]["e3"]
    assert texts[at[0]]["text"].startswith("On January 4") and at[0] == at[2] and at[1] == at[3] == 0 and shown["open"][0]["events"] == ["e3"]


def test_a_reading_with_errors_arrives_and_a_person_settles_them(site, tmp_path):
    doc = site.deal("demo")["doc"]
    last = doc["events"].pop()
    assert bring(site, tmp_path, doc) == "imported, with 1 errors to settle"
    assert site.deal("demo")["numbers"] and "Bidder b2 came in" in messages(site)
    site.save("demo", "austin", 1, {"do": "bidder", "bidder": {"id": "b2", "name": "Bidder b2", "type": "financial"}})  # the old error does not block other work
    check_all(site)
    with pytest.raises(Refused, match="Bidder b2 came in"):
        site.sign("demo", "austin", 2)
    site.save("demo", "austin", 2, {"do": "event", "event": {k: v for k, v in last.items() if k != "id"}})
    site.sign("demo", "austin", 3)


def test_a_ledger_in_an_older_format_is_refused_in_plain_words(site, tmp_path):
    doc = {**site.deal("demo")["doc"], "format": "ledger-json-v3"}
    assert "older format" in bring(site, tmp_path, doc)
    with site.changing() as db:
        db.execute("UPDATE versions SET doc = ?", (json.dumps(doc),))
    with pytest.raises(Refused, match="older format"):
        site.deal("demo")


def test_a_sign_off_covers_one_version_and_every_ledger_leaves_as_it_stands(site, tmp_path):
    with pytest.raises(Refused, match="Austin changed this deal"):
        site.save("demo", "austin", 0, {"do": "bidder", "bidder": {"id": "b2", "name": "Bidder b2", "type": "financial"}})
        site.sign("demo", "alex", 0)
    site.tick("demo", "alex", 1, "e1", True)
    with pytest.raises(Refused, match="4 are not"):
        site.sign("demo", "alex", 1)
    check_all(site, "alex")
    site.sign("demo", "alex", 1)
    signed = site.deal("demo")["signed"]
    assert (signed["who"], signed["checked"], signed["events"]) == ("alex", 5, 5) and site.export(tmp_path / "out") == ["demo"]
    assert site.add(tmp_path / "demo.json") == "kept the ledger people have worked on"
    site.save("demo", "austin", 1, {"do": "move", "id": "e2", "later": True})
    assert site.deal("demo")["signed"] is None and site.export(tmp_path / "out") == ["demo"]
    assert json.loads((tmp_path / "out/demo.json").read_text()) == site.deal("demo")["doc"]
    copy = site.backup(tmp_path / "copies", keep=2)
    assert Ledgers(copy, site.filings).deal("demo")["doc"] == site.deal("demo")["doc"]


def test_questions_and_warnings_are_open_until_a_person_settles_them(site, tmp_path):
    doc = site.deal("demo")["doc"]
    doc["questions"], doc["bidders"][0]["type"] = [{"question": "Who left?", "recommendation": "b2", "events": ["e3"]}], "unknown"
    assert bring(site, tmp_path, doc, share=0) == "imported"  # nobody had worked on the first reading
    shown = site.deal("demo")
    assert not shown["whole"] and [(p["kind"], p["events"]) for p in shown["open"]] == [("question", ["e3"]), ("warning", ["e4"]), ("warning", ["e4"])]
    for item, message in (("q0", "Who left"), ("e4", "type of the winner"), ("e1", "4 are not")):
        with pytest.raises(Refused, match=message):
            site.sign("demo", "austin", 1)
        site.tick("demo", "austin", 1, item, True)
    check_all(site)
    site.sign("demo", "austin", 1)
    assert bring(site, tmp_path, doc) == "kept the ledger people have worked on"


def test_a_comment_stays_with_its_entry_changes_nothing_and_only_its_writer_deletes_it(site, tmp_path):
    site.comment("demo", "alex", "e2", " Is this the first price? ")
    site.comment("demo", "austin", "", "Read again")
    shown = site.deal("demo")
    assert [(c["item"], c["who"], c["text"]) for c in shown["comments"]] == [("e2", "alex", "Is this the first price?"), ("", "austin", "Read again")]
    assert shown["n"] == 0 and not shown["checks"] and not shown["trail"] and site.list()[0]["comments"] == 2
    assert site.add(tmp_path / "demo.json") == "kept the ledger people have worked on"
    for item, text, message in (("e2", " ", "empty"), ("e99", "Hm", "no longer")):
        with pytest.raises(Refused, match=message):
            site.comment("demo", "alex", item, text)
    with pytest.raises(Refused, match="Only the person"):
        site.uncomment("demo", "austin", shown["comments"][0]["id"])
    site.save("demo", "austin", 0, {"do": "delete", "id": "e2"})
    assert len(site.deal("demo")["comments"]) == 2
    site.uncomment("demo", "alex", shown["comments"][0]["id"])
    assert [c["who"] for c in site.deal("demo")["comments"]] == ["austin"]


def test_a_deal_outside_the_draw_can_be_signed_off_and_stays_out_of_the_error_rate(site, tmp_path):
    bring(site, tmp_path, site.deal("demo")["doc"], share=0)
    check_all(site, "alex")
    site.sign("demo", "alex", 1)
    assert site.deal("demo")["signed"]["who"] == "alex" and site.report() == ([], [])


def test_a_warning_that_arises_after_an_entry_was_ticked_is_open_again(site):
    def typed(kind):
        return {"do": "bidder", "bidder": {"id": "b1", "name": "Bidder b1", "type": kind}}
    check_all(site)
    site.save("demo", "austin", 0, typed("unknown"))
    assert [p["events"] for p in site.deal("demo")["open"]] == [["e4"], ["e4"]]
    with pytest.raises(Refused, match="type of the winner"):
        site.sign("demo", "austin", 1)
    site.save("demo", "austin", 1, typed("financial"))
    check_all(site)
    site.undo("demo", "austin", 2)
    assert len(site.deal("demo")["open"]) == 2


def test_the_draw_rests_on_the_name_and_the_share_alone():
    names = [f"deal-{n}" for n in range(1000)]
    few = {name for name in names if drawn(name, 0.1)}
    assert 70 < len(few) < 130 and few < {name for name in names if drawn(name, 0.3)} and all(drawn(name, 1) for name in names)


def test_the_report_counts_corrections_and_missed_entries_by_type(site):
    site.save("demo", "austin", 0, {"do": "event", "event": {**site.deal("demo")["doc"]["events"][1], "price": {"low": 11.5, "high": 12}}})
    site.save("demo", "austin", 1, {"do": "event", "event": quoted(ev("announced", t=20), *SIGNED)})
    site.save("demo", "austin", 2, {"do": "event", "event": {**site.deal("demo")["doc"]["events"][0], "note": "Fine"}})  # a note is no error
    assert site.report() == ([], [])  # nothing is signed off yet
    check_all(site)
    site.sign("demo", "austin", 3)
    deals, rows = site.report()
    found = {row["type"]: (row["checked"], row["corrected"], row["missed"], row["rate"]) for row in rows}
    assert deals == ["demo"] and found == {"enters": (1, 0, 0, 0), "offer": (2, 1, 0, 0.5), "out": (1, 0, 0, 0), "signed": (1, 0, 0, 0), "announced": (0, 0, 1, 1), "bidder": (2, 0, 0, 0), "all entries": (7, 1, 1, 0.25)}
    assert "offer                 2          1       0       50.0%     97.5%  demo 1" in report_text(deals, rows)


def test_a_new_entry_never_takes_the_number_of_a_deleted_one(site):
    site.save("demo", "austin", 0, {"do": "delete", "id": "e5"})
    site.save("demo", "austin", 1, {"do": "event", "event": quoted(out("b2", "silent"), *SIGNED)})
    check_all(site)
    site.sign("demo", "austin", 2)
    assert next((row["checked"], row["corrected"], row["missed"]) for row in site.report()[1] if row["type"] == "out") == (1, 1, 1)


def test_the_record_of_changes_names_bidders_and_tells_one_from_yes(site):
    first = site.deal("demo")["doc"]["events"][0]
    site.save("demo", "austin", 0, {"do": "event", "event": {**first, "who": ["b1"], "count": {"n": 2, "strategic": 1}}})
    site.save("demo", "austin", 1, {"do": "bidder", "bidder": {"id": "b1", "name": "Bidder b1", "type": "financial", "public": False}})
    assert [step["what"] for step in site.deal("demo")["trail"]] == [
        f"enters, Bidder b1, Bidder b2, {day(1)}: who from Bidder b1, Bidder b2 to Bidder b1; count from nothing to 2, strategic 1", "Bidder b1: public from nothing to no"]


@pytest.mark.parametrize("errors, enough", [(0, 59), (1, 93), (2, 124), (3, 153)])  # the usual sample sizes for 5% with 95% confidence
def test_the_highest_likely_error_rate_is_exact(errors, enough):
    assert highest_rate(errors, enough) < 0.05 < highest_rate(errors, enough - 1) and highest_rate(5, 5) == 1 and highest_rate(400, 9000) < 0.05


def test_going_straight_to_one_bidder_is_a_final_round_of_one():
    shown = answers.view(ledger(nda(["b1", "b2"], count={"n": 4, "strategic": 1, "financial": 3}), ev("round", ["b1", "b2"], 2), offer("b1", 10), offer("b2", 9), out("b2", t=5),
                                ev("round", "b1", 5, final=True), offer("b1", 12, 6, formal="contract_talks"), out((), "silent", count={"n": 2}), sign()))
    assert [value(shown, key) for key in ("entered", "first", "advanced", "final", "exits")] == ["4", "2", "1", "1", "0 left, 1 cut, 2 silent"]
    assert next(n["detail"] for n in shown["numbers"] if n["key"] == "entered") == "1 strategic, 3 financial"


def test_a_last_bidder_that_signs_without_a_new_offer_has_answered_and_later_offers_have_not():
    shown = answers.view(ledger(nda(["b1", "b2"]), ev("round", ["b1", "b2"], 2), offer("b1", 10), offer("b2", 9), out("b2", t=5), ev("round", "b1", 5, final=True), sign(t=9),
                                ev("round", t=10, count={"n": 40}), offer("b3", 13, 12), out("b3", "left", 14)))
    final = next(n for n in shown["numbers"] if n["key"] == "final")
    assert (final["value"], final["detail"], final["events"], value(shown, "advanced")) == ("1", "Bidder b1", ["e6", "e7"], "1")


def test_the_nine_numbers_use_the_sale_that_was_signed():
    doc = ledger(nda("b1"), offer("b1", 9, 2), ev("ended", t=3), nda(["b1", "b2"], 5), offer("b1", 12, 6), sign(t=9), out("b2", "silent", 9))
    shown = answers.view(doc)
    assert (value(shown, "entered"), value(shown, "winner")) == ("2", "Bidder b1, 12.00")
    assert set(next(n["events"] for n in shown["numbers"] if n["key"] == "entered")) == {"e4"}
    assert shown["sales"][0]["outcome"] == "ended without a deal"


def test_a_bidder_that_lost_twice_is_told_apart():
    ended = ledger(nda(["b1", "b2"]), offer("b2", 9), out("b2", t=4), ev("ended", t=5), nda(["b1", "b2"], 6), offer("b2", 11, 7), out("b2", t=8), sign(t=9))
    after = ledger(nda(["b1", "b2"]), offer("b2", 9), out("b2", t=4), sign(t=5), offer("b2", 13, 6), out("b2", "left", 7))
    assert [[w["name"] for w in answers.view(doc)["worth"]] for doc in (ended, after)] == [["Bidder b2 (sale 1)", "Bidder b2 (sale 2)"], ["Bidder b2", "Bidder b2 (after signing)"]]
    assert all(len({w["key"] for w in answers.view(doc)["worth"]}) == 2 for doc in (ended, after))


def request(server, path, body=None, **headers):
    port = server.server_port
    headers = {"Host": f"localhost:{port}", "Origin": f"http://localhost:{port}", "Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}}
    try:
        with urlopen(Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode() if body else None, headers)) as reply:
            return reply.status, reply.read()
    except HTTPError as error:
        return error.code, error.read()


@pytest.fixture
def serve(site):
    running = []

    def start(**options):
        server = make_server(site, 0, **options)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return server
    yield start
    for server in running:
        server.shutdown()
        server.server_close()


def test_on_this_machine_only_the_page_itself_can_change_a_ledger(serve, site):
    server = serve(local_user="austin")
    rename = {"n": 0, "change": {"do": "bidder", "bidder": {"id": "b2", "name": "Party B", "type": "strategic"}}}
    assert request(server, "/")[0] == request(server, "/page/app.js")[0] == request(server, "/api/deals")[0] == 200
    assert request(server, "/page/../server.py")[0] == request(server, "/page/%2e%2e/server.py")[0] == 404
    assert request(server, "/api/save/demo", rename, Origin="https://elsewhere.example")[0] == 403
    assert request(server, "/api/save/demo", rename, Content_Type="text/plain")[0] == 403
    assert request(server, "/api/deals", Host="elsewhere.example")[0] == 401
    assert site.deal("demo")["n"] == 0
    assert request(server, "/api/save/demo", rename)[0] == 200 and request(server, "/api/save/demo", rename)[0] == 409
    assert request(server, "/api/save/demo", {"n": 1})[0] == 400


def test_the_public_site_knows_people_only_by_a_verified_token(serve, monkeypatch):
    monkeypatch.setenv(access.TEAM_ENV, "https://team.cloudflareaccess.com")
    monkeypatch.setenv(access.AUD_ENV, "site")
    good, bad = (jwk.JWK.generate(kty="RSA", size=2048, kid="k1") for _ in range(2))
    monkeypatch.setattr(access, "fetch_keys", lambda url: json.dumps({"keys": [good.export_public(as_dict=True)]}))
    server = serve(origin="https://deals.example")

    def ask(key=good, **claims):
        token = jwt.JWT(header={"alg": "RS256", "kid": "k1"}, claims={"iss": "https://team.cloudflareaccess.com", "aud": ["site"], "exp": int(time.time()) + 600,
                                                                      "email": "a.gorbenko@ucl.ac.uk", **claims})
        token.make_signed_token(key)
        return request(server, "/api/setup", Host="deals.example", Cf_Access_Jwt_Assertion=token.serialize())
    status, body = ask()
    assert status == 200 and json.loads(body)["who"] == "alex"
    assert {ask(key=bad)[0], ask(aud=["other"])[0], ask(exp=int(time.time()) - 600)[0], ask(email="stranger@ucl.ac.uk")[0]} == {401}
    assert request(server, "/api/deals", Host="deals.example", Cf_Access_Authenticated_User_Email="a.gorbenko@ucl.ac.uk")[0] == 401


def test_the_page_has_words_for_every_kind_of_event_and_names_no_field_the_format_lacks():
    words, given = (PAGE / "words.js").read_text(encoding="utf-8"), setup()
    assert all(f"{kind}:" in words and given["guide"][shown["section"]] for kind, shown in given["kinds"].items())
    known = set()

    def collect(schema):
        for name, field in schema.get("properties", {}).items():
            known.add(name)
            if isinstance(field, dict):
                known.update(field.get("enum", ()), field.get("items", {}).get("enum", ()))
                collect(field)
    for schema in (given["bidder"], {"properties": given["common"]}, *({"properties": kind["fields"]} for kind in given["kinds"].values())):
        collect(schema)
    tables = re.findall(r"^const (?:NAMES|PLAIN|SAYS) = \{.+?\};$", words + (PAGE / "form.js").read_text(encoding="utf-8"), re.M | re.S)
    used = {name for table in tables for name in re.findall(r"(\w+): (?=['(]|\w+ =>)", table)}
    assert len(tables) == 3 and len(used) > 40 and used <= known, used - known


# Enough of a browser to open a form, type in it and see what it sends.
BROWSER = """
const made = [], sent = [], alert = () => {}, location = { pathname: '/' }, matchMedia = () => ({});
const node = () => {
  const n = { nodeType: 1, kids: [], text: '', append: (...kids) => n.kids.push(...kids), replaceChildren() {}, addEventListener() {}, querySelectorAll: () => [],
    get firstChild() { return n.kids[0]; }, get value() { return n.text; }, set value(v) { n.text = String(v); } };
  made.push(n);
  return n;
};
const document = { createElement: node, getElementById: node, addEventListener() {}, body: node() };
const fetch = async (path, { body }) => { sent.push(JSON.parse(body)); return { json: () => ({ error: 'only a test' }) }; };
const type = (label, text) => { made.findLast(n => n.kids[0]?.kids?.[0] === label).kids[1].value = text; };
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_a_new_quotation_keeps_what_was_typed_and_an_undated_signing_can_be_shown(site):
    scripts = "".join((PAGE / name).read_text(encoding="utf-8") for name in ("words.js", "form.js", "app.js")).removesuffix("start();\n")
    steps = """
S = fresh();
const open = editEvent(event('e2'));
type('price', '$1,012.75'); type('date', '2020-01-05'); type(NAMES.when, 'early January');
open.submit({ quote: 'its "best" offer', page: '2' }).then(() => {
  console.log(JSON.stringify([sent.at(-1).change.event, shownValue({ key: 'signed', value: 'none', events: ['e4'] })]));
  process.exit();
});"""
    given = f"SETUP = {json.dumps(setup())}; D = {json.dumps(site.deal('demo'))};"
    done = subprocess.run(["node", "-"], input=BROWSER + scripts + given + steps, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [{"id": "e2", "type": "offer", "who": ["b1"], "price": {"low": 1012.75, "high": 1012.75}, "date": "2020-01-05", "when": "early January",
                                        "quote": 'its "best" offer', "page": "2"}, "none"]
