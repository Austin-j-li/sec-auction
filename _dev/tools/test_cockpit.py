"""The audit site: finding a passage, changing a ledger, who may do it and what a sign-off means."""
import hashlib
import json
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from auction import derive
from cockpit import access, answers, ledgers
from cockpit.filing import Filing
from cockpit.ledgers import Ledgers, Refused
from cockpit.server import make_server
from test_auction import day, ev, ledger, nda, offer, sign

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
                 quoted(offer("b1", 12, 3), "Bidder b1 offered $12.00 per share", "2"), quoted(offer("b2", 11, 3), 'its "best" offer was $11.00', "2"),
                 quoted(sign(t=20), "The parties signed.", "3"))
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


def test_a_quotation_is_found_on_its_page_however_the_tags_split_it():
    filing = Filing(PAGES.encode())
    first, start, last, end = filing.find("Bidder b1 offered $12.00 per share", "2")
    assert first == last and filing.texts[first][start:end] == "Bidder b1 offered $12.00 per share" and filing.pages[first] == "2"
    assert filing.find('its "best" offer was $11.00') and filing.find("Fee $5") and not filing.find("offered $13.00")
    shown = [p["text"] for p in filing.paragraphs()]
    assert "Fee | $5" in shown and "1987" not in filing.pages and filing.pages[filing.find("The parties signed.")[0]] == "3"
    assert filing.texts[filing.background("1-3")[0]] == "Background of the Merger" and filing.background("40-50") == [0, len(filing.texts) - 1]


def test_a_change_moves_the_numbers_and_undo_brings_them_back(site):
    before = site.deal("demo")
    assert (value(before, "exits"), before["worth"][0]["value"]) == ("0 left, 1 cut, 0 silent", "11.00 or more")
    leaves = {"type": "leaves", "who": ["b2"], "by": "bidder", "limit": 11.5, "date": day(3), "quote": 'Bidder b2 said its "best" offer was $11.00', "page": "2"}
    change = {"do": "event", "event": leaves}
    assert value(site.preview("demo", change), "exits") == "1 left, 0 cut, 0 silent" and site.deal("demo")["n"] == 0
    site.save("demo", "austin", 0, change, "It named a limit")
    after = site.deal("demo")
    assert [e["type"] for e in after["doc"]["events"]] == ["enters", "offer", "offer", "leaves", "signed"]  # after the offer quoted in the same passage
    assert after["worth"][0]["value"] == "11.00 to 11.50" and after["checks"] == {"e5": "austin"} and after["trail"][0]["why"] == "It named a limit"
    site.save("demo", "alex", 1, {"do": "delete", "id": "e5"})
    site.undo("demo", "alex", 2)
    assert value(site.deal("demo"), "exits") == "1 left, 0 cut, 0 silent" and len(site.deal("demo")["trail"]) == 1
    site.undo("demo", "alex", 3)
    again = site.deal("demo")
    assert again["doc"] == before["doc"] and not again["trail"] and not again["checks"]
    with pytest.raises(Refused, match="no change to undo"):
        site.undo("demo", "alex", 4)


def test_a_new_date_moves_an_event_and_a_broken_ledger_is_never_saved(site):
    late = {**site.deal("demo")["doc"]["events"][1], "date": day(5)}
    site.save("demo", "austin", 0, {"do": "event", "event": late})
    assert [e["id"] for e in site.deal("demo")["doc"]["events"]] == ["e1", "e3", "e2", "e4"]
    for broken in ({**late, "quote": "Words the filing lacks"}, {k: v for k, v in late.items() if k != "price"}, {k: v for k, v in late.items() if k != "date"}):
        assert site.preview("demo", {"do": "event", "event": broken})["errors"]
        with pytest.raises(Refused):
            site.save("demo", "austin", 1, {"do": "event", "event": broken})
    assert site.deal("demo")["n"] == 1


def test_a_sign_off_covers_one_version_and_only_signed_ledgers_leave(site, tmp_path):
    with pytest.raises(Refused, match="Austin changed this deal"):
        site.save("demo", "austin", 0, {"do": "bidder", "bidder": {"id": "b2", "name": "Bidder b2", "type": "strategic"}})
        site.sign("demo", "alex", 0)
    site.tick("demo", "alex", 1, "e1", True)
    site.sign("demo", "alex", 1)
    signed = site.deal("demo")["signed"]
    assert (signed["who"], signed["checked"], signed["events"]) == ("alex", 1, 4) and site.export(tmp_path / "out") == ["demo"]
    assert site.add(tmp_path / "demo.json") == "kept the ledger people have worked on"
    site.save("demo", "austin", 1, {"do": "move", "id": "e2", "later": True})
    assert site.deal("demo")["signed"] is None and site.export(tmp_path / "later") == []
    copy = site.backup(tmp_path / "copies", keep=2)
    assert Ledgers(copy, site.filings).deal("demo")["doc"] == site.deal("demo")["doc"]


def test_open_questions_block_a_sign_off(site, tmp_path):
    doc = site.deal("demo")["doc"]
    doc["questions"] = [{"question": "Who left?", "recommendation": "b2", "changes": "Exits", "events": ["e3"]}]
    (tmp_path / "demo.json").write_text(json.dumps(doc), encoding="utf-8")
    assert site.add(tmp_path / "demo.json") == "imported"  # nobody had worked on the first reading
    with pytest.raises(Refused, match="questions"):
        site.sign("demo", "austin", 1)
    site.tick("demo", "austin", 1, "q0", True)
    site.sign("demo", "austin", 1)


def test_going_straight_to_one_bidder_counts_as_one_advanced():
    start = [nda(["b1", "b2"]), ev("round", ["b1", "b2"], 2), offer("b1", 10), offer("b2", 9)]
    shown = [answers.view(ledger(*start, *more, sign())) for more in (
        [ev("exclusivity", "b1", 5, now="granted")], [ev("round", ["b1", "b2"], 5), ev("exclusivity", "b1", 7, now="granted")])]
    assert [value(numbers, "advanced") for numbers in shown] == ["1", "2"]


def test_the_ten_numbers_use_the_sale_that_was_signed():
    doc = ledger(nda("b1"), offer("b1", 9, 2), {"type": "decision", "decides": "stop", "date": day(3), "quote": "x", "page": "1"},
                 nda(["b1", "b2"], 5), offer("b1", 12, 6), sign(t=9))
    shown = answers.view(doc)
    assert (value(shown, "entered"), value(shown, "winner"), value(shown, "firm")) == ("2", "Bidder b1, 12.00", "1")
    assert set(next(n["events"] for n in shown["numbers"] if n["key"] == "entered")) == {"e4"}
    assert derive.tables(doc)[0]["sales"][0]["outcome"] == "ended without a deal"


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
    delete = {"n": 0, "change": {"do": "delete", "id": "e3"}}
    assert request(server, "/")[0] == request(server, "/page/app.js")[0] == request(server, "/api/deals")[0] == 200
    assert request(server, "/page/../server.py")[0] == request(server, "/page/%2e%2e/server.py")[0] == 404
    assert request(server, "/api/save/demo", delete, Origin="https://elsewhere.example")[0] == 403
    assert request(server, "/api/save/demo", delete, Content_Type="text/plain")[0] == 403
    assert request(server, "/api/deals", Host="elsewhere.example")[0] == 401
    assert site.deal("demo")["n"] == 0
    assert request(server, "/api/save/demo", delete)[0] == 200 and request(server, "/api/save/demo", delete)[0] == 409
    assert request(server, "/api/save/demo", {"n": 1})[0] == 400


def test_the_public_site_knows_people_only_by_a_verified_token(serve, monkeypatch):
    jwk, jwt = pytest.importorskip("jwcrypto.jwk"), pytest.importorskip("jwcrypto.jwt")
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


def test_every_kind_of_event_has_its_words_on_the_page():
    from cockpit.server import PAGE, setup
    words, given = (PAGE / "words.js").read_text(encoding="utf-8"), setup()
    assert all(f"{kind}:" in words and given["guide"][shown["section"]] for kind, shown in given["kinds"].items())
    assert ledgers.BACKGROUND <= given["kinds"].keys()
