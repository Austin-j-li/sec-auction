#!/usr/bin/env python3
"""Loopback HTTP service for the editable ledger cockpit."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))
from cockpit import access, ask, data, provenance, runs  # noqa: E402
from cockpit.workspace import Missing, WorkspaceError  # noqa: E402

DEFAULT_PORT = 8778
MAX_JSON = 1024 * 1024
READER_EMAILS = {"junyu.li.24@ucl.ac.uk": "austin", "a.gorbenko@ucl.ac.uk": "alex"}
SLUG_PATH_RE = re.compile(r"/api/(deal|filing)/([^/]*)")
DEAL_ACTION_RE = re.compile(
    r"/api/deal/([^/]*)/(history|changes|export|edit|comments|activity|seen|jobs|versions|compare|review|rebase|ask)"
)
LOOKUP_RE = re.compile(r"/api/lookup/([0-9a-f]{32})")
DEAL_VISIBILITY_RE = re.compile(r"/api/deals/([^/]*)/visibility")
INSTRUCTION_RE = re.compile(r"/api/instructions/([0-9a-f]{12})")
ACCOUNT_PATHS = {f"/api/account/{p}": p for p in runs.CONNECT_ACTIVE}
PAGE_PATH_RE = re.compile(r"/deal/[^/]*/?|/activity/?|/settings/?|/instructions/?")
POST_ONLY_DEAL_ACTIONS = frozenset({"edit", "seen", "versions"})
POST_DEAL_ACTIONS = POST_ONLY_DEAL_ACTIONS | {"comments", "jobs", "review", "ask"}


class Handler(BaseHTTPRequestHandler):
    cockpit: data.Cockpit = data.default()
    access_verifier = access.Verifier()
    server_version = "LedgerCockpit/2"
    csrf_token = secrets.token_urlsafe(32)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"{self.address_string()} {fmt % args}\n")

    def __getattr__(self, name: str) -> Any:
        if name.startswith("do_") and name not in ("do_GET", "do_POST"):
            return self._not_allowed
        raise AttributeError(name)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self.close_connection = True
        body = json.dumps({"error": message or self.responses.get(code, ("error",))[0]}).encode()
        self._send(body, "application/json; charset=utf-8", code, Connection="close")

    def _send(
        self,
        body: bytes,
        content_type: str,
        status: int = 200,
        *,
        cache_control: str = "no-store",
        **headers: str,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, value: Any, status: int = 200) -> None:
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        self._send(body, "application/json; charset=utf-8", status)

    def _require_ws(self) -> None:
        if not self.cockpit.workspace.available:
            raise Missing("workspace unavailable")

    def _identity(self) -> tuple[str, bool]:
        """(reader, may edit). On the public host the reader comes only from a verified Cloudflare Access token
        (access.py); the plain email header, which any local process can forge, is ignored."""
        host = (self.headers.get("Host") or "").lower()
        local_hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if (
            host in local_hosts
            and self.client_address[0] in ("127.0.0.1", "::1")
            and os.environ.get("COCKPIT_REQUIRE_ACCESS") != "1"
        ):
            has_cf = bool(
                self.headers.get("Cf-Access-Jwt-Assertion")
                or self.headers.get("Cf-Access-Authenticated-User-Email")
            )
            return ("local", not has_cf)
        expected = os.environ.get("COCKPIT_PUBLIC_ORIGIN", "").rstrip("/").lower()
        if not expected or host != urlparse(expected).netloc.lower():
            return ("unknown", False)
        actor = READER_EMAILS.get(self.access_verifier.email(self.headers.get("Cf-Access-Jwt-Assertion")) or "")
        return (actor or "unknown", actor is not None)

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin or origin == "null":
            return False
        parsed = urlparse(origin)
        if (
            parsed.scheme not in ("http", "https")
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or parsed.username
            or parsed.password
        ):
            return False
        host = (self.headers.get("Host") or "").lower()
        if host in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}:
            return origin.lower() == f"http://{host}"
        expected = os.environ.get("COCKPIT_PUBLIC_ORIGIN", "").rstrip("/").lower()
        return bool(expected and origin.lower() == expected and parsed.netloc.lower() == host)

    def _dispatch(self, fn) -> None:
        try:
            fn()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except data.DealNotFound as exc:
            self._json({"error": str(exc)}, 404)
        except data.DealUnavailable as exc:
            self._json({"error": str(exc)}, 409)
        except WorkspaceError as exc:
            self._json({"error": str(exc)}, exc.status)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json({"error": "invalid JSON"}, 400)
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            self._json({"error": f"internal error ({type(exc).__name__}); see the server log"}, 500)

    def do_GET(self) -> None:
        self._dispatch(self._route_get)

    def do_POST(self) -> None:
        self._dispatch(self._route_post)

    def _route_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        q = parse_qs(parsed.query)
        ck = self.cockpit

        def one(key: str, default: str | None = None) -> str | None:
            return (q.get(key) or [default])[0] or default

        actor, can_edit = self._identity()
        if path == "/api/session":
            return self._json({
                "user": actor,
                "can_edit": can_edit,
                "csrf_token": self.csrf_token if can_edit else None,
            })
        if path.startswith("/api/") and actor == "unknown":
            return self._json({"error": "sign in to read the cockpit"}, 401)
        if path == "/api/deals":
            return self._json(ck.list_deals(actor))
        if path == "/api/account":
            return self._json(ck.runs.account(actor))
        if (
            path in ("/api/instructions", "/api/seed", "/api/activity")
            or INSTRUCTION_RE.fullmatch(path)
            or LOOKUP_RE.fullmatch(path)
        ):
            self._require_ws()
            if path == "/api/instructions":
                return self._json(ck.instructions.list())
            if path == "/api/seed":
                return self._json(ck.deals.seed_search((one("q", "") or "")[:100]))
            if m := INSTRUCTION_RE.fullmatch(path):
                seq = one("seq")
                if seq is not None and not re.fullmatch(r"[0-9]{1,9}", seq):
                    return self._json({"error": "invalid seq"}, 400)
                return self._json(ck.instructions.detail(m[1], int(seq) if seq else None))
            if m := LOOKUP_RE.fullmatch(path):
                return self._json(ck.deals.lookup(m[1]))
            try:
                before = int(one("before")) if one("before") else None
                limit = int(one("limit", "100"))
            except ValueError:
                return self._json({"error": "invalid paging"}, 400)
            if before is not None and not 0 <= before < 2**63:
                return self._json({"error": "invalid paging"}, 400)
            return self._json(
                ck.trace.activity(
                    actor,
                    one("slug"),
                    actor=one("actor"),
                    kind=one("kind"),
                    before=before,
                    limit=limit,
                    account=True,
                )
            )
        if m := SLUG_PATH_RE.fullmatch(path):
            kind = m[1]
            slug = unquote(m[2])
            if kind == "filing":
                return self._json(ck.filing_payload(slug))
            ver = one("version", "working")
            payload = ck.deal(slug, version=ver)
            if ck.workspace.available:
                payload.update(self._deal_extras(slug, actor, ver))
            return self._json({**payload, "reader": actor})
        if m := DEAL_ACTION_RE.fullmatch(path):
            slug = unquote(m[1])
            action = m[2]
            self._require_ws()
            if action in POST_ONLY_DEAL_ACTIONS:
                return self._not_allowed()
            simple = {
                "history": lambda: ck.workspace.history(slug),
                "changes": lambda: ck.workspace.changes(slug),
                "jobs": lambda: ck.runs.jobs(slug),
                "comments": lambda: ck.trace.comments(slug),
                "review": lambda: {"deal_review": ck.trace.deal_review(slug)},
                "rebase": lambda: ck.workspace.rebase_preview(slug, one("to", "") or ""),
            }
            if action in simple:
                return self._json(simple[action]())
            if action == "ask":
                if not can_edit:
                    return self._json({"error": "Sign in to use Ask Claude."}, 403)
                return self._json(ask.conversation(ck, slug, actor))
            if action == "compare":
                left = one("from", "base")
                right = one("to", "working")
                if left == "base":
                    left = ck.workspace.working_base(slug, ck.workspace.item(slug))["id"]
                return self._json(ck.workspace.compare(slug, left, right))
            if action == "activity":
                try:
                    return self._json(ck.trace.activity(actor, slug, limit=int(one("limit", "200"))))
                except ValueError:
                    return self._json({"error": "invalid limit"}, 400)
            ver = one("version", "working")
            fmt = one("format", "json")
            if fmt not in ("json", "xlsx"):
                return self._json({"error": "invalid format"}, 400)
            content, name, ctype = provenance.download(ck, slug, ver, fmt)
            return self._send(content, ctype, Content_Disposition=f'attachment; filename="{name}"')
        if DEAL_VISIBILITY_RE.fullmatch(path):
            return self._not_allowed()
        if path.startswith("/api/"):
            return self._json({"error": "not found"}, 404)
        if path.startswith("/assets/"):
            dist = (HERE / "dist/assets").resolve()
            asset = (dist / unquote(path.removeprefix("/assets/"))).resolve()
            if dist not in asset.parents or not asset.is_file():
                return self._json({"error": "not found"}, 404)
            return self._send(
                asset.read_bytes(),
                mimetypes.guess_type(asset.name)[0] or "application/octet-stream",
                cache_control="public, max-age=31536000, immutable",
            )
        if path in ("/", "/index.html") or PAGE_PATH_RE.fullmatch(path):
            idx = HERE / "dist/index.html"
            if not idx.is_file():
                return self._json({"error": "frontend not built: _dev/tools/cockpit/dist/index.html is missing"}, 503)
            return self._send(idx.read_bytes(), "text/html; charset=utf-8")
        return self._json({"error": "not found"}, 404)

    def _route_post(self) -> None:
        path = urlparse(self.path).path
        ck = self.cockpit
        m = DEAL_ACTION_RE.fullmatch(path)
        vis = DEAL_VISIBILITY_RE.fullmatch(path)
        if (
            path not in ACCOUNT_PATHS
            and path not in ("/api/deals", "/api/instructions")
            and not vis
            and (not m or m[2] not in POST_DEAL_ACTIONS)
        ):
            return self._not_allowed()
        self._require_ws()
        actor, can_edit = self._identity()
        if (
            not can_edit
            or not self._origin_ok()
            or not secrets.compare_digest(self.headers.get("X-Cockpit-CSRF") or "", self.csrf_token)
        ):
            return self._json({"error": "write authorization failed"}, 403)
        if self.headers.get_content_type() != "application/json":
            return self._json({"error": "JSON content type required"}, 415)
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._json({"error": "content length required"}, 411)
        if not 0 < length <= MAX_JSON:
            return self._json({"error": "request body size out of range"}, 413)
        body = json.loads(self.rfile.read(length))
        if path == "/api/deals":
            return self._json(ck.deals.request(actor, body))
        if path == "/api/instructions":
            return self._json(ck.instructions.request(actor, body))
        if path in ACCOUNT_PATHS:
            return self._json(ck.runs.account_action(actor, body, ACCOUNT_PATHS[path]))
        if vis:
            return self._json(ck.deals.visibility(unquote(vis[1]), actor, body))
        slug = unquote(m[1])
        action = m[2]
        handlers = {
            "ask": lambda: ask.request(ck, slug, actor, body),
            "jobs": lambda: ck.runs.job_action(slug, actor, body),
            "versions": lambda: ck.runs.version_action(slug, actor, body),
            "comments": lambda: ck.trace.comment(slug, body, actor),
            "seen": lambda: ck.trace.mark_seen(slug, body, actor),
            "review": lambda: ck.trace.set_deal_review(slug, body, actor),
            "edit": lambda: {**ck.workspace.edit(slug, body, actor), **self._deal_extras(slug, actor), "reader": actor},
        }
        return self._json(handlers[action]())

    def _deal_extras(self, slug: str, actor: str, version: str = "working") -> dict[str, Any]:
        return {**self.cockpit.trace.deal_extras(slug, actor, version), **self.cockpit.deals.visibility_of(slug)}

    def _not_allowed(self) -> None:
        return self._json({"error": "method not allowed"}, 405)


def make_server(port: int, cockpit: data.Cockpit | None = None) -> ThreadingHTTPServer:
    handler = Handler
    if cockpit is not None:
        handler = type(
            "BoundHandler",
            (Handler,),
            {"cockpit": cockpit, "csrf_token": secrets.token_urlsafe(32)},
        )
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def _warm(cockpit: data.Cockpit) -> None:
    try:
        cockpit.list_deals()
    except Exception as exc:
        sys.stderr.write(f"cockpit warm-up failed: {type(exc).__name__}: {exc}\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Editable ledger review cockpit")
    ap.add_argument("--port", type=int, default=int(os.environ.get("COCKPIT_PORT") or DEFAULT_PORT))
    ap.add_argument(
        "--repo-root",
        type=Path,
        default=data.REPO_ROOT,
        help="repository root (default: this checkout)",
    )
    ap.add_argument("--no-warm", action="store_true")
    args = ap.parse_args(argv)
    cockpit = data.Cockpit(args.repo_root)
    if os.environ.get("COCKPIT_PUBLIC_ORIGIN") and not Handler.access_verifier.configured:
        print(
            f"warning: COCKPIT_PUBLIC_ORIGIN is set but {access.TEAM_ENV} and {access.AUD_ENV} are not "
            "(or jwcrypto is missing); nobody can sign in on the public site, and it shows no deals",
            file=sys.stderr,
            flush=True,
        )
    httpd = make_server(args.port, cockpit)
    if not args.no_warm:
        threading.Thread(target=_warm, args=(cockpit,), daemon=True).start()
    print(f"ledger cockpit -> http://127.0.0.1:{args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
