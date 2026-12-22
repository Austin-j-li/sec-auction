#!/usr/bin/env python3
"""The audit site.

    python3 _dev/tools/cockpit/server.py --database FILE --as austin     # on this machine, for one person
    python3 _dev/tools/cockpit/server.py --database FILE                 # behind Cloudflare Access (see access.py)

The second form needs COCKPIT_PUBLIC_ORIGIN and the two COCKPIT_ACCESS_ settings. Only a verified login gets anything but the empty page.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
import traceback
from urllib.parse import urlsplit

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from auction import format as fmt  # noqa: E402
from cockpit import access  # noqa: E402
from cockpit.ledgers import BACKGROUND, Ledgers, Refused  # noqa: E402
import fetch_filing  # noqa: E402

PAGE = Path(__file__).with_name("page")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".woff2": "font/woff2"}
PEOPLE = {"junyu.li.24@ucl.ac.uk": "austin", "a.gorbenko@ucl.ac.uk": "alex"}
MAX_BODY = 1 << 20
# Which part of the guide governs each kind of event.
GOVERNS = {"The bidders": "enters teams_up", "The offers": "offer negotiating", "Leaving": "leaves limit still_in exclusivity", "The end": "signed amended announced terminated"}


def setup() -> dict:
    """The ledger's fields with their meaning, and the guide by section, so that the page repeats neither."""
    guide = dict(re.findall(r"^## ([^\n]+)\n+(.+?)(?=\n## |\Z)", fmt.GUIDE.read_text(encoding="utf-8"), re.M | re.S))
    section = {kind: name for name, kinds in GOVERNS.items() for kind in kinds.split()}
    return {"kinds": {kind: {"meaning": meaning, "fields": fields, "required": required.split(), "section": section.get(kind, "The sale"), "background": kind in BACKGROUND}
                      for kind, (meaning, fields, required) in fmt.EVENTS.items()},
            "common": fmt.COMMON, "bidder": fmt.build_schema()["properties"]["bidders"]["items"], "guide": guide}


class Handler(BaseHTTPRequestHandler):
    ledgers: Ledgers
    local_user = ""
    origin = ""
    verifier: access.Verifier | None = None

    def log_message(self, form: str, *args) -> None:
        sys.stderr.write(f"{form % args}\n")

    def _send(self, body: bytes, kind: str = "application/json", status: int = 200) -> None:
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                            "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
                            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'"}.items():
            self.send_header(name, str(value))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value: object, status: int = 200) -> None:
        self._send(json.dumps(value, ensure_ascii=False).encode(), status=status)

    def _who(self) -> str:
        """Who is asking. A public request is known only by its verified token, never by a plain header."""
        if self.headers.get("Host", "").lower() != urlsplit(self.origin).netloc:
            return ""
        if self.local_user:
            return self.local_user
        email = self.verifier.email(self.headers.get("Cf-Access-Jwt-Assertion"))
        return PEOPLE.get(email or "", "")

    def _answer(self, work) -> None:
        try:
            self._json(work())
        except Refused as refusal:
            self._json({"error": str(refusal)}, 409)
        except (KeyError, TypeError, ValueError) as error:
            traceback.print_exc()
            self._json({"error": f"The request was not understood ({type(error).__name__})."}, 400)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            file = PAGE / path.removeprefix("/page/") if path.startswith("/page/") else PAGE / "index.html"
            if file.parent != PAGE or file.suffix not in TYPES or not file.is_file():
                return self._json({"error": "not found"}, 404)
            return self._send(file.read_bytes(), TYPES[file.suffix])
        if not (who := self._who()):
            return self._json({"error": "Sign in to see the deals."}, 401)
        name, _, deal = path.removeprefix("/api/").partition("/")
        work = {"setup": lambda: {"who": who, **setup()}, "deals": self.ledgers.list, "deal": lambda: self.ledgers.deal(deal),
                "filing": lambda: self.ledgers.filing(deal).paragraphs()}.get(name)
        self._answer(work) if work else self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        who = self._who()
        # A page of another site cannot send this content type, or its own origin, without the browser asking first.
        if not who or self.headers.get("Origin", "").lower() != self.origin or self.headers.get_content_type() != "application/json":
            return self._json({"error": "Sign in again to make changes."}, 403)
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 < size <= MAX_BODY:
            return self._json({"error": "The request is too large."}, 413)
        body = self.rfile.read(size)
        name, _, deal = urlsplit(self.path).path.removeprefix("/api/").partition("/")

        def work():
            asked = json.loads(body)
            if name == "preview":
                return self.ledgers.preview(deal, asked["change"])
            do = {"save": lambda: self.ledgers.save(deal, who, asked["n"], asked["change"], asked.get("why", "")),
                  "undo": lambda: self.ledgers.undo(deal, who, asked["n"]), "sign": lambda: self.ledgers.sign(deal, who, asked["n"]),
                  "check": lambda: self.ledgers.tick(deal, who, asked["n"], asked["item"], asked["on"])}[name]
            do()
            return self.ledgers.deal(deal)
        self._answer(work)


def make_server(ledgers: Ledgers, port: int, *, local_user: str = "", origin: str = "") -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), type("Site", (Handler,), {}))
    site = server.RequestHandlerClass
    site.ledgers, site.local_user = ledgers, local_user
    site.origin = f"http://localhost:{server.server_port}" if local_user else origin.rstrip("/").lower()
    site.verifier = None if local_user else access.Verifier()
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--filings", action="append", type=Path, help="folder with filings and their MANIFEST.csv (repeatable, default raw_filing)")
    parser.add_argument("--port", type=int, default=8778)
    parser.add_argument("--as", dest="user", choices=sorted(PEOPLE.values()), help="work on this machine without a login, as this person")
    args = parser.parse_args()
    origin = os.environ.get("COCKPIT_PUBLIC_ORIGIN", "")
    if not args.user and not (origin and access.settings()):
        parser.error("give --as, or set COCKPIT_PUBLIC_ORIGIN and the COCKPIT_ACCESS_ settings")
    ledgers = Ledgers(args.database, fetch_filing.filings(args.filings or [fetch_filing.RAW]))
    server = make_server(ledgers, args.port, local_user=args.user or "", origin=origin)
    print(f"{server.RequestHandlerClass.origin} from port {server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
