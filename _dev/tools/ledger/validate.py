"""Lean Layer 1 validator for ``ledger-json-v2`` deal ledgers.

Pure Python stdlib + BeautifulSoup4 (zero third-party ``jsonschema`` dependency).
Executes Draft 2020-12 JSON Schema from ``spec.build_json_schema()`` directly
for structural/type/enum/pattern rules, followed by relational FK, chronology,
domain integrity checks, filing identity, verbatim quotes and advisory warnings.
"""

from __future__ import annotations

import csv
import datetime as dt
from decimal import Decimal
import hashlib
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from . import spec
from .normalize import normalize
from .deadlines import request_schedule
from .participation import synthesize_exits

CHECKER_VERSION = "ledger.validate.v2.5"

_SCHEMA_CACHE: dict[str, Any] | None = None
_RE_CACHE: dict[str, re.Pattern[str]] = {}

# Public dataclasses & quote helpers
@dataclass(frozen=True)
class ValidationIssue:
    severity: str  # "error" | "warning"
    category: str  # "mechanical" | "semantic"
    code: str
    path: str
    message: str
    event_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "severity": self.severity, "category": self.category,
            "code": self.code, "path": self.path, "message": self.message,
        }
        if self.event_id is not None:
            out["event_id"] = self.event_id
        return out


@dataclass(frozen=True)
class QuoteStats:
    checked: bool
    total_events: int
    matched: int
    unmatched: int

    @property
    def match_rate(self) -> float | None:
        return None if (not self.checked or self.total_events == 0) else (self.matched / self.total_events)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked, "total_events": self.total_events,
            "matched": self.matched, "unmatched": self.unmatched,
            "match_rate": round(self.match_rate, 6) if self.match_rate is not None else None,
        }


@dataclass
class ValidationReport:
    schema_version: str = spec.SCHEMA_VERSION
    ok: bool = True
    fatal: bool = False
    status: str = "pass"
    input_path: str | None = None
    filing_path: str | None = None
    mechanical_errors: list[ValidationIssue] = field(default_factory=list)
    semantic_warnings: list[ValidationIssue] = field(default_factory=list)
    quote_stats: QuoteStats = field(default_factory=lambda: QuoteStats(False, 0, 0, 0))

    @property
    def issues(self) -> list[ValidationIssue]:
        return [*self.mechanical_errors, *self.semantic_warnings]

    @property
    def error_count(self) -> int:
        return len(self.mechanical_errors)

    @property
    def warning_count(self) -> int:
        return len(self.semantic_warnings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version, "ok": self.ok, "fatal": self.fatal, "status": self.status,
            "input_path": self.input_path, "filing_path": self.filing_path,
            "summary": {
                "mechanical_errors": self.error_count, "semantic_warnings": self.warning_count,
                "total_issues": self.error_count + self.warning_count,
            },
            "quote_stats": self.quote_stats.to_dict(),
            "mechanical_errors": [i.to_dict() for i in self.mechanical_errors],
            "semantic_warnings": [i.to_dict() for i in self.semantic_warnings],
        }

    def to_mechanical_errors_dict(self) -> dict[str, Any]:
        """Only this report reaches the reader. Host paths can reveal the assigned guide."""
        return {
            "schema_version": self.schema_version, "ok": self.ok, "fatal": self.fatal,
            "status": "error" if self.fatal else ("fail" if self.mechanical_errors else "pass"),
            "error_count": self.error_count, "quote_stats": self.quote_stats.to_dict(),
            "errors": [i.to_dict() for i in self.mechanical_errors],
        }

    def write_report(self, path: Path | str) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        return out

    def write_mechanical_errors(self, path: Path | str) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(self.to_mechanical_errors_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        return out


def _str(v: Any) -> str | None:
    return v if isinstance(v, str) else None


def _is_int(v: Any) -> bool:
    return (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and math.isfinite(v) and v.is_integer())


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _words(v: str) -> int:
    cleaned = spec.normalize_contiguous(v)
    return len(cleaned.split()) if cleaned else 0


def assigned_filing_date(
    filing_path: Path | str | None, date_filed: str | None = None, *, deal: str | None, sha256: str | None = None,
    repo_root: Path = spec.REPO_ROOT,
) -> str:
    """Match the deal, bytes and date before dispatch or use of an assigned filing."""
    dates = {date_filed} if date_filed else set()
    if filing_path:
        path = Path(filing_path)
        match = re.fullmatch(r"(.+)_(\d{4}-\d{2}-\d{2})_[^/]+\.(?:html?|txt)", path.name, re.I)
        if match:
            if deal and match[1] != deal:
                raise ValueError(f"The assigned deal is {deal}. The SEC filename identifies {match[1]}.")
            deal = match[1]
            dates.add(match[2])
        local = next((p / "MANIFEST.csv" for p in (path.parent, path.parent.parent)
                      if (p / "MANIFEST.csv").is_file()), None)
        manifest = local or repo_root / "raw_filing" / "MANIFEST.csv"
        if path.is_file() and manifest.is_file():
            digest = (sha256 or hashlib.sha256(path.read_bytes()).hexdigest()).strip().lower()
            with manifest.open(encoding="utf-8-sig", newline="") as handle:
                rows = [
                    r for r in csv.DictReader(handle)
                    if Path(r.get("file") or "").name.casefold() == path.name.casefold()
                    or ((not local or path.parent.name == r.get("deal"))
                        and (r.get("sha256") or "").strip().lower() == digest)
                    or ((r.get("deal") == deal or (not deal and path.parent.name == r.get("deal")))
                        and (r.get("document") or "").casefold() == path.name.casefold())
                ]
            if (local and not rows) or len(rows) > 1 or (rows and deal and rows[0].get("deal") != deal):
                raise ValueError(f"The SEC filing assignment for {path.name} differs from the manifest.")
            if rows and digest != (rows[0].get("sha256") or "").strip().lower():
                raise ValueError(f"The SEC filing hash differs from the manifest for {deal}.")
            if rows and rows[0].get("date_filed"):
                dates.add(rows[0]["date_filed"])
    if not dates:
        raise ValueError("The SEC filing date is missing. Supply the date from the filing assignment.")
    if len(dates) > 1 or any(spec.parse_iso_date(d) is None for d in dates):
        raise ValueError(f"Invalid or conflicting assigned SEC filing dates: {sorted(dates)}")
    return next(iter(dates))


def load_filing_texts(filing_path: Path | str) -> tuple[str, ...]:
    """Parse SEC HTML filing with BS4 into normalized renderings matching cockpit quote locator."""
    soup = BeautifulSoup(Path(filing_path).read_bytes(), "html.parser")
    for el in soup(["script", "style", "noscript"]):
        el.decompose()
    texts = tuple(dict.fromkeys(
        t for t in (spec.normalize_contiguous(soup.get_text(" ")), spec.normalize_contiguous(soup.get_text(""))) if t
    ))
    if not texts:
        raise ValueError("parsed filing contains no text")
    return texts


def quote_in_filing(quote: str, filing_texts: tuple[str, ...]) -> bool:
    norm = spec.normalize_contiguous(quote)
    return bool(norm) and any(norm in t for t in filing_texts)


_PRICE_CONTEXT = 500
_AMOUNT = re.compile(
    r"(?P<currency>[$£€¥]\s*|\b[A-Z]{3}\s+)?(?<![\d.,])"
    r"(?P<value>\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)"
    r"(?!\d|[.,]\d|\s*(?:%|×|(?i:x|times|percent|thousand|million|billion)\b))"
    r"(?P<unit>\s+(?i:per|a)\s+(?i:share|unit)\b)?"
)


def _price_near_quote(upfront: dict[str, Any], quote: str, filing_texts: tuple[str, ...]) -> bool:
    """Look for all stated endpoints around a single occurrence of the quote."""
    prices = {Decimal(str(upfront[k])) for k in ("val", "lo", "hi") if k in upfront}
    needle = spec.normalize_contiguous(quote)
    for text in filing_texts:
        start = text.find(needle)
        while start >= 0:
            # The next sentence may separate cash at closing from a contingent payment.
            end = start + len(needle) + _PRICE_CONTEXT
            amounts = set()
            for match in _AMOUNT.finditer(text, max(0, start - _PRICE_CONTEXT)):
                if match.end("value") > end:
                    break
                # A day of the month or a bidder count alone cannot support a price.
                if match["currency"] or match["unit"] or "." in match["value"]:
                    amounts.add(Decimal(match["value"].replace(",", "")))
            if prices <= amounts:
                return True
            start = text.find(needle, start + 1)
    return False


# Pure-stdlib Draft 2020-12 JSON Schema evaluator (SSOT = spec.build_json_schema)
def _compiled_re(pattern: str) -> re.Pattern[str]:
    rx = _RE_CACHE.get(pattern)
    if rx is None:
        rx = _RE_CACHE[pattern] = re.compile(pattern)
    return rx


def _get_schema() -> dict[str, Any]:
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is None:
        _SCHEMA_CACHE = spec.build_json_schema()
    return _SCHEMA_CACHE


def _check_schema(
    node: Any,
    subschema: dict[str, Any],
    defs: dict[str, Any],
    path: str,
    errors: list[tuple[str, str, str, str | None]] | None,
    eid: str | None = None,
) -> bool:
    """Validate ``node`` against Draft 2020-12 ``subschema`` (probes silently if ``errors is None``)."""
    if "$ref" in subschema:
        return _check_schema(node, defs[subschema["$ref"].split("/")[-1]], defs, path, errors, eid)

    ok = True

    def fail(code: str, p: str, msg: str) -> None:
        nonlocal ok
        ok = False
        if errors is not None:
            errors.append((code, p, msg, eid))

    exp_type = subschema.get("type")
    if exp_type is not None:
        type_ok = (
            (exp_type == "object" and isinstance(node, dict))
            or (exp_type == "array" and isinstance(node, list))
            or (exp_type == "string" and isinstance(node, str))
            or (exp_type == "integer" and _is_int(node))
            or (exp_type == "number" and _is_num(node))
            or (exp_type == "boolean" and isinstance(node, bool))
        )
        if not type_ok:
            fail("schema.root_type" if path == "$" else "schema.type", path, f"Expected {exp_type}; got {type(node).__name__}.")
            return False

    if "const" in subschema and (type(node) is not type(subschema["const"]) or node != subschema["const"]):
        fail("schema.const", path, f"Expected {subschema['const']!r}; got {node!r}.")
    if "enum" in subschema and not any(type(node) is type(o) and node == o for o in subschema["enum"]):
        fail("schema.enum", path, f"Invalid value {node!r}; expected one of {subschema['enum']}.")

    if isinstance(node, str):
        if "minLength" in subschema and len(node) < subschema["minLength"]:
            fail("schema.type", path, f"String length must be >= {subschema['minLength']}.")
        if "pattern" in subschema and _compiled_re(subschema["pattern"]).search(node) is None:
            fail("schema.pattern", path, f"Value {node!r} fails pattern {subschema['pattern']!r}.")
        if subschema.get("format") == "date" and spec.parse_iso_date(node) is None:
            fail("date.invalid", path, f"Invalid ISO calendar date {node!r}.")
    elif _is_num(node):
        if "minimum" in subschema and node < subschema["minimum"]:
            fail("schema.range", path, f"Value {node} must be >= {subschema['minimum']}.")
        if "maximum" in subschema and node > subschema["maximum"]:
            fail("schema.range", path, f"Value {node} must be <= {subschema['maximum']}.")
        if ok and "multipleOf" in subschema and Decimal(str(node)) % Decimal(str(subschema["multipleOf"])):
            fail("schema.precision", path, f"Value {node} must be a multiple of {subschema['multipleOf']}.")
        if "exclusiveMinimum" in subschema and node <= subschema["exclusiveMinimum"]:
            fail("schema.range", path, f"Value {node} must be > {subschema['exclusiveMinimum']}.")
    elif isinstance(node, list):
        if "minItems" in subschema and len(node) < subschema["minItems"]:
            fail("schema.type", path, f"Array must have >= {subschema['minItems']} item(s).")
        if subschema.get("uniqueItems"):
            seen: set[str] = set()
            for idx, item in enumerate(node):
                key = json.dumps(item, sort_keys=True, default=str)
                if key in seen:
                    fail("schema.unique", f"{path}[{idx}]", f"Duplicate item {item!r}.")
                seen.add(key)
        if isinstance(subschema.get("items"), dict):
            is_evs = path == "events"
            for idx, item in enumerate(node):
                c_eid = _str(item.get("id")) if (is_evs and isinstance(item, dict)) else eid
                if not _check_schema(item, subschema["items"], defs, f"{path}[{idx}]", errors, c_eid):
                    ok = False
    elif isinstance(node, dict):
        props = subschema.get("properties") or {}
        for req in subschema.get("required") or ():
            if req not in node:
                fail("schema.required", req if path == "$" else f"{path}.{req}", f"Missing required property {req!r}.")
        if subschema.get("additionalProperties") is False:
            for k in node:
                if k not in props:
                    fail("schema.additional_property", k if path == "$" else f"{path}.{k}", f"Unexpected property {k!r}.")
        for k, v in node.items():
            if k in props and not _check_schema(v, props[k], defs, k if path == "$" else f"{path}.{k}", errors, eid):
                ok = False

    if "not" in subschema and _check_schema(node, subschema["not"], defs, path, None, eid):
        fail("schema.constraint", path, "Value violates negated schema constraint.")
    if "if" in subschema:
        branch = subschema.get("then") if _check_schema(node, subschema["if"], defs, path, None, eid) else subschema.get("else")
        if isinstance(branch, dict) and not _check_schema(node, branch, defs, path, errors, eid):
            ok = False
    for clause in subschema.get("allOf") or ():
        if not _check_schema(node, clause, defs, path, errors, eid):
            ok = False
    if "anyOf" in subschema and not any(_check_schema(node, c, defs, path, None, eid) for c in subschema["anyOf"]):
        fail("schema.constraint", path, "Value failed all anyOf alternatives.")
    if "oneOf" in subschema:
        matches = sum(1 for c in subschema["oneOf"] if _check_schema(node, c, defs, path, None, eid))
        if matches != 1:
            options = [" + ".join(c["required"]) for c in subschema["oneOf"] if c.get("required")]
            hint = f" Give exactly one of: {'; '.join(options)}." if options else ""
            fail("schema.constraint", path, f"{'No' if not matches else 'More than one'} allowed form matches.{hint}")
    return ok


# Relational, Chronology, Quote & High-Signal Lint Validator
class LedgerValidator:
    def __init__(
        self,
        data: Any,
        *,
        filing_texts: tuple[str, ...] | None = None,
        input_path: str | None = None,
        filing_path: str | None = None,
        date_filed: str | None = None,
        repo_root: Path = spec.REPO_ROOT,
    ) -> None:
        self.data = normalize(data)
        self.filing_texts = filing_texts
        self.input_path = input_path
        self.filing_path = filing_path
        self.date_filed = date_filed
        self.repo_root = repo_root
        self.errors: list[ValidationIssue] = []
        self.warnings: list[ValidationIssue] = []
        self.quote_total = 0
        self.quote_matched = 0

    def err(self, code: str, path: str, message: str, *, event_id: str | None = None) -> None:
        self.errors.append(ValidationIssue("error", "mechanical", code, path, message, event_id))

    def warn(self, code: str, path: str, message: str, *, event_id: str | None = None) -> None:
        self.warnings.append(ValidationIssue("warning", "semantic", code, path, message, event_id))

    def run(self) -> ValidationReport:
        schema = _get_schema()
        schema_errs: list[tuple[str, str, str, str | None]] = []
        _check_schema(self.data, schema, schema["$defs"], "$", schema_errs)
        for code, path, msg, eid in schema_errs:
            self.err(code, path, msg, event_id=eid)
        if not schema_errs:
            self._check_domain()
        elif self.filing_texts is not None and isinstance(self.data, dict) and isinstance(self.data.get("events"), list):
            # There is one repair pass, so report invented quotes together with the schema errors.
            for idx, ev in enumerate(self.data["events"]):
                if isinstance(ev, dict) and (quote := _str(ev.get("quote"))):
                    self._quote_found(quote, f"events[{idx}]", _str(ev.get("id")))
        ok = not self.errors
        return ValidationReport(
            schema_version=spec.SCHEMA_VERSION,
            ok=ok,
            fatal=False,
            status="fail" if not ok else ("pass_with_warnings" if self.warnings else "pass"),
            input_path=self.input_path,
            filing_path=self.filing_path,
            mechanical_errors=self.errors,
            semantic_warnings=self.warnings,
            quote_stats=QuoteStats(self.filing_texts is not None, self.quote_total, self.quote_matched, self.quote_total - self.quote_matched),
        )

    def _quote_found(self, quote: str, path: str, eid: str | None) -> bool:
        self.quote_total += 1
        if quote_in_filing(quote, self.filing_texts or ()):
            self.quote_matched += 1
            return True
        self.err("quote.not_found", f"{path}.quote", f"Quote not found verbatim in filing: {quote!r}.", event_id=eid)
        return False

    def _check_domain(self) -> None:
        deal = self.data.get("deal") if isinstance(self.data.get("deal"), dict) else {}
        filing_date = spec.parse_iso_date(deal.get("filing_date"))
        try:
            assigned = assigned_filing_date(
                self.filing_path, self.date_filed, deal=deal.get("slug"), repo_root=self.repo_root,
            ) if self.filing_path or self.date_filed else None
        except (OSError, ValueError, csv.Error) as exc:
            self.err("input.filing_metadata", "deal.filing_date", str(exc))
        else:
            if assigned and assigned != deal.get("filing_date"):
                self.err("deal.filing_date_mismatch", "deal.filing_date", f"The SEC filing date is {assigned}.")
                filing_date = spec.parse_iso_date(assigned)

        proc_by_id: dict[str, dict[str, Any]] = {}
        proc_nums: list[int] = []
        for idx, p in enumerate(self.data.get("processes") or () if isinstance(self.data.get("processes"), list) else ()):
            if not isinstance(p, dict):
                continue
            pid = _str(p.get("id"))
            if pid:
                if pid in proc_by_id:
                    self.err("id.duplicate", f"processes[{idx}].id", f"Duplicate process id {pid!r}.")
                else:
                    proc_by_id[pid] = p
            if _is_int(p.get("process_num")):
                proc_nums.append(int(p["process_num"]))
        if proc_nums and proc_nums != list(range(1, len(proc_nums) + 1)):
            self.err("process.num_sequence", "processes", f"process_num must be consecutive 1..{len(proc_nums)}; got {proc_nums}.")

        party_by_id: dict[str, dict[str, Any]] = {}
        for idx, pt in enumerate(self.data.get("parties") or () if isinstance(self.data.get("parties"), list) else ()):
            if not isinstance(pt, dict):
                continue
            pid, role = _str(pt.get("id")), _str(pt.get("role"))
            if pid:
                if pid in party_by_id:
                    self.err("id.duplicate", f"parties[{idx}].id", f"Duplicate party id {pid!r}.")
                else:
                    party_by_id[pid] = pt
                if role in spec.PARTY_ROLE_PREFIXES and not pid.startswith(spec.PARTY_ROLE_PREFIXES[role]):
                    self.err("party.id_prefix", f"parties[{idx}].id", f"Party id {pid!r} must start with {spec.PARTY_ROLE_PREFIXES[role]!r} for role {role!r}.")

        events = self.data.get("events") if isinstance(self.data.get("events"), list) else []
        ev_dates = spec.resolve_events_dates(events)

        event_by_id: dict[str, dict[str, Any]] = {}
        event_idx_by_id: dict[str, int] = {}
        round_by_id: dict[str, dict[str, Any]] = {}
        rounds_by_proc: dict[str, list[int]] = defaultdict(list)
        used_procs, used_parties, party_pivoted = set(), set(), set()
        party_events: dict[str, set[str]] = defaultdict(set)
        alt_refs: list[tuple[str, str | None, dict[str, Any]]] = []
        excl_reqs: list[tuple[str, str, str, dt.date | None, str | None]] = []
        bid_excl_reqs: dict[tuple[str, str, dt.date | None], str] = {}
        earliest_possible: dt.date | None = None
        proc_r1_opened, proc_signed, terminated = set(), set(), set()
        last_process = 0
        restarted: set[str] = set()
        proc_last_date_any = {}
        round_last_date: dict[tuple[str, str], dt.date | None] = {}
        proc_first_date: dict[str, tuple[dt.date, str]] = {}
        proc_last_excl_grantee: dict[str, str] = {}
        round_excl_ended: dict[tuple[str, str], str | None] = {}
        procs_with_final: set[str] = set()
        whole_bids, inferred_openings = 0, False

        missing_party = False

        def check_party_fks(
            ids: Any, fpath: str, eid: str | None, *, roles: frozenset[str] = spec.BIDDER_ROLES, code: str = "fk.party_id", ban_partial: bool = False,
        ) -> list[str]:
            nonlocal missing_party
            if not isinstance(ids, list):
                return []
            out: list[str] = []
            for k, ref in enumerate(ids):
                r_s = _str(ref)
                if not r_s:
                    continue
                out.append(r_s)
                pt = party_by_id.get(r_s)
                if pt is None:
                    missing_party = True
                    self.err(code, f"{fpath}[{k}]", f"Unknown party_id {r_s!r}.", event_id=eid)
                elif _str(pt.get("role")) not in roles:
                    self.err(code, f"{fpath}[{k}]", f"Party {r_s!r} has role {pt.get('role')!r}; expected {sorted(roles)}.", event_id=eid)
                elif ban_partial and pt.get("scope_only_partial") is True:
                    self.err(code, f"{fpath}[{k}]", f"Party {r_s!r} is scope_only_partial and cannot be linked here.", event_id=eid)
                else:
                    used_parties.add(r_s)
            return out

        for idx, ev in enumerate(events):
            if not isinstance(ev, dict):
                continue
            path, eid = f"events[{idx}]", _str(ev.get("id"))
            if eid:
                if eid in event_by_id:
                    self.err("id.duplicate", f"{path}.id", f"Duplicate event id {eid!r}.", event_id=eid)
                else:
                    event_by_id[eid], event_idx_by_id[eid] = ev, idx

            proc_id = _str(ev.get("process_id"))
            valid_proc = bool(proc_id and proc_id in proc_by_id)
            if proc_id and not valid_proc:
                self.err("fk.process_id", f"{path}.process_id", f"Unknown process_id {proc_id!r}.", event_id=eid)
            elif proc_id:
                used_procs.add(proc_id)

            et = _str(ev.get("event_type"))
            valid_et = bool(et and et in spec.EVENT_TYPE_TO_EXCEL)
            if valid_et and et is not None:
                allowed = spec.EVENT_CORE_FIELDS | spec.EVENT_PAYLOAD_FIELDS_BY_TYPE[et]
                for k in ev:
                    if k in spec.EVENT_ALL_PAYLOAD_FIELDS and k not in allowed:
                        self.err("event.payload_forbidden_for_type", f"{path}.{k}", f"Property {k!r} is not allowed on {et!r}.", event_id=eid)

            pid = _str(ev.get("party_id"))
            is_target = pid == spec.TARGET_PARTY_ID
            party = party_by_id.get(pid) if (pid and not is_target) else None
            role = _str(party.get("role")) if party else ("target" if is_target else None)
            is_cohort = role == "cohort"
            if pid and not is_target:
                if party is None:
                    missing_party = True
                    self.err("fk.party_id", f"{path}.party_id", f"Unknown party_id {pid!r}.", event_id=eid)
                else:
                    used_parties.add(pid)
                    if valid_et and et is not None:
                        party_events[pid].add(et)
                        if et == "withdrew" and ev.get("scope_pivot_partial") is True:
                            party_pivoted.add(pid)

            if valid_et and et is not None and role is not None:
                if party and party.get("scope_only_partial") is True and et != "other_scope_bid" and not ev.get("partial_signing"):
                    self.err("domain.scope_only_partial", f"{path}.party_id", f"scope_only_partial party {pid!r} may only make a partial bid or sign a partial agreement.", event_id=eid)

            _, d_from, d_to = ev_dates[idx]
            if d_from is not None and d_to is not None and d_from > d_to:
                self.err("date.range_order", f"{path}.date_from", f"date_from ({d_from}) exceeds date_to ({d_to}).", event_id=eid)
            when_s = _str(ev.get("when"))
            if when_s and spec.EXACT_WHEN_DAY_RE.fullmatch(when_s.strip()):
                self.err("date.exact_in_when", f"{path}.when", f"Exact date {when_s!r} must use 'date' shorthand.", event_id=eid)
            if when_s and d_from is None and d_to is None:
                self.warn("date.unbounded_when", f"{path}.when", f"Imprecise timing {when_s!r} has neither date_from nor date_to.", event_id=eid)
            if d_to and earliest_possible and d_to < earliest_possible:
                self.err("chronology.order", path, f"The latest possible date ({d_to}) precedes a prior event's lower bound ({earliest_possible}).", event_id=eid)
            if d_from and (earliest_possible is None or d_from > earliest_possible):
                earliest_possible = d_from
            if filing_date and d_from and d_from > filing_date:
                self.err("date.after_filing", path, "The entire event falls after the filing. Record only the earlier notice.", event_id=eid)
            if filing_date and (late := spec.parse_iso_date(ev.get("last_late_bid_date"))) and late > filing_date:
                self.err("date.after_filing", f"{path}.last_late_bid_date", "A reported response cannot follow the filing.", event_id=eid)
            if et in {"deadline_set", "deadline_revised"}:
                check_party_fks(ev.get("recipient_party_ids"), f"{path}.recipient_party_ids", eid, ban_partial=True)
                due = spec.parse_iso_date(ev.get("due_date"))
                if d_from and due and d_from > due:
                    self.err("deadline.notice_after_due", path, "Notice comes after its due date.", event_id=eid)

            quote_s = _str(ev.get("quote"))
            if quote_s:
                if re.search(r"(?:\(|\[)\s*(?:pp?\.|pages?)\s*\d+(?:\s*[-–]\s*\d+)?\s*[)\]]\s*$", quote_s, re.I):
                    self.warn("quote.page_citation", f"{path}.quote", "Check for a trailing page citation. Keep page numbers in page or also_pages.", event_id=eid)
                wc = _words(quote_s)
                if wc < spec.QUOTE_MIN_WORDS or wc > spec.QUOTE_MAX_WORDS:
                    self.err("quote.word_count", f"{path}.quote", f"Quote has {wc} word(s); must be {spec.QUOTE_MIN_WORDS}-{spec.QUOTE_MAX_WORDS}.", event_id=eid)
                if self.filing_texts is not None:
                    if self._quote_found(quote_s, path, eid):
                        upfront = ev.get("upfront")
                        agreed_price = deal.get("agreed_upfront_price")
                        agreed_match = (
                            et == "merger_agreement_signed"
                            and isinstance(upfront, dict)
                            and upfront.get("kind") == "point"
                            and _is_num(upfront.get("val"))
                            and _is_num(agreed_price)
                            and Decimal(str(upfront["val"])) == Decimal(str(agreed_price))
                        )
                        if (
                            et in {"bid", "merger_agreement_signed"}
                            and upfront
                            and not agreed_match
                            and not _price_near_quote(upfront, quote_s, self.filing_texts)
                        ):
                            self.warn(
                                "bid.price_not_near_quote",
                                f"{path}.upfront",
                                "Check the upfront price or its calculation. The quote and the surrounding "
                                f"{_PRICE_CONTEXT} characters on each side do not show all amounts as prices.",
                                event_id=eid,
                            )
            note_s = _str(ev.get("note"))
            if note_s:
                nwc = _words(note_s)
                if nwc > spec.NOTE_WARN_WORDS:
                    self.warn("note.word_count", f"{path}.note", f"Note has {nwc} words (target <= {spec.NOTE_WARN_WORDS}).", event_id=eid)

            rid, stage = _str(ev.get("round_id")), _str(ev.get("stage"))
            if valid_et and et == "round_opened":
                inferred_openings = inferred_openings or (ev.get("inferred") is True)
                if ev.get("opening_trigger") in spec.REOPEN_TRIGGERS:
                    procs_with_final.discard(proc_id)
                if ev["finality"] in {"announced_final", "inferred_final"}:
                    procs_with_final.add(proc_id)
                rnum = ev.get("round_num")
                if rid:
                    if rid in round_by_id:
                        self.err("rounds.opening_count", f"{path}.round_id", f"Duplicate round_opened for round {rid!r} (already defined in process {round_by_id[rid]['process_id']!r}; round_id must be deal-unique).", event_id=eid)
                    else:
                        round_by_id[rid] = {"id": rid, "process_id": proc_id, "round_num": int(rnum) if _is_int(rnum) else rnum, "opening_trigger": _str(ev.get("opening_trigger")), "finality": _str(ev.get("finality"))}
                        if proc_id and _is_int(rnum):
                            rounds_by_proc[proc_id].append(int(rnum))
                            if int(rnum) == 1:
                                proc_r1_opened.add(proc_id)
                inv = set(check_party_fks(ev.get("invited_ids"), f"{path}.invited_ids", eid, ban_partial=True))
                exc = set(check_party_fks(ev.get("excluded_ids"), f"{path}.excluded_ids", eid, ban_partial=True))
                if inv & exc:
                    self.err("round.invited_excluded_overlap", path, f"invited_ids and excluded_ids overlap on {sorted(inv & exc)}.", event_id=eid)
            elif rid:
                if rid not in round_by_id:
                    self.err("fk.round_id", f"{path}.round_id", f"Round {rid!r} used before its round_opened event (or unknown).", event_id=eid)
                elif proc_id and round_by_id[rid]["process_id"] != proc_id:
                    self.err("fk.round_process_mismatch", f"{path}.round_id", f"Round {rid!r} belongs to {round_by_id[rid]['process_id']!r}, not {proc_id!r}.", event_id=eid)
            elif stage == "pre" and proc_id and proc_id in proc_r1_opened and et not in spec.EXIT_EVENT_TYPES:
                self.err("round.pre_after_opening", f"{path}.stage", f"stage 'pre' allowed only before round 1 of {proc_id!r} opens (except exits).", event_id=eid)
            elif stage == "post" and proc_id and proc_id not in proc_signed and et not in spec.PROCESS_MARKER_EVENT_TYPES:
                self.err("round.post_before_signing", f"{path}.stage", f"stage 'post' allowed only after whole-company signing in {proc_id!r}.", event_id=eid)

            if "count" in ev:
                if not is_cohort:
                    self.err("count.non_cohort", f"{path}.count", f"count is cohort-only; found role={role!r}.", event_id=eid)
                elif isinstance(ev["count"], dict):
                    cnt, ck = ev["count"], _str(ev["count"].get("kind"))
                    if ck == "range" and _is_int(cnt.get("lo")) and _is_int(cnt.get("hi")) and cnt["lo"] > cnt["hi"]:
                        self.err("count.range_order", f"{path}.count", "count.lo exceeds count.hi.", event_id=eid)
                    if ck in spec.COUNT_N_MIN_TWO_KINDS and _is_int(cnt.get("n")) and cnt["n"] < 2:
                        self.err("count.n_min_two", f"{path}.count.n", f"count.kind={ck!r} requires n >= 2.", event_id=eid)
                    if ck == "cohort_remainder" and et not in spec.EXIT_EVENT_TYPES:
                        self.err("count.cohort_remainder_exits_only", f"{path}.count.kind", "cohort_remainder is exits-only.", event_id=eid)
                    names = check_party_fks(cnt.get("named_ids"), f"{path}.count.named_ids", eid, roles=frozenset({"bidder"}), ban_partial=True)
                    maximum = cnt.get("hi") if ck == "range" else cnt.get("n") if ck in {"exact", "at_most", "fewer_than", "nearly"} else None
                    if maximum is not None and len(names) > maximum - int(ck in {"fewer_than", "nearly"}):
                        self.err("count.excess_named", f"{path}.count.named_ids", "More named members than the reported cohort permits.", event_id=eid)
            elif is_cohort and valid_et and et in spec.COUNT_REQUIRED_FOR_COHORT_EVENT_TYPES:
                self.err("count.required", path, f"Cohort event {et!r} requires a 'count' object.", event_id=eid)

            if "from_cohorts" in ev:
                fcs = check_party_fks(ev["from_cohorts"], f"{path}.from_cohorts", eid, roles=frozenset({"cohort"}), code="fk.from_cohorts", ban_partial=True)
                if pid and pid in fcs:
                    self.err("fk.from_cohorts", f"{path}.from_cohorts", f"Party {pid!r} cannot reference itself in from_cohorts.", event_id=eid)
                if is_cohort and et not in spec.COHORT_SOURCE_EVENT_TYPES:
                    self.err("count.aggregate_cohort_link_role", f"{path}.from_cohorts", f"Cohort-role from_cohorts forbidden on {et!r}.", event_id=eid)
            if ev.get("outside_cohorts") is True and role != "bidder":
                self.err("count.outside_cohorts_single_only", f"{path}.outside_cohorts", "outside_cohorts is single-bidder only.", event_id=eid)

            if valid_et and (et in spec.BID_EVENT_TYPES or et == "merger_agreement_signed"):
                if et == "bid":
                    whole_bids += 1
                    if isinstance(ev.get("upfront"), dict) and _str(ev["upfront"].get("kind")) == "range":
                        lo_u, hi_u = ev["upfront"].get("lo"), ev["upfront"].get("hi")
                        if _is_num(lo_u) and _is_num(hi_u) and lo_u > hi_u:
                            self.err("bid.range_order", f"{path}.upfront", "upfront.lo exceeds upfront.hi.", event_id=eid)
                if isinstance(ev.get("stock"), dict) and _str(ev["stock"].get("kind")) == "range":
                    lo_s, hi_s = ev["stock"].get("lo"), ev["stock"].get("hi")
                    if _is_num(lo_s) and _is_num(hi_s) and lo_s > hi_s:
                        self.err("bid.range_order", f"{path}.stock", "stock.lo exceeds stock.hi.", event_id=eid)
                if not is_cohort:
                    if ev.get("mixed_cohort_formality") is True:
                        self.err("bid.cohort_only_flag", f"{path}.mixed_cohort_formality", "mixed_cohort_formality is cohort-only.", event_id=eid)
                    if isinstance(ev.get("cvr"), dict) and ev["cvr"].get("cohort_partial") is True:
                        self.err("bid.cohort_only_flag", f"{path}.cvr.cohort_partial", "cvr.cohort_partial is cohort-only.", event_id=eid)
                    if isinstance(ev.get("conditions"), dict) and ev["conditions"].get("cohort_conditions_vary") is True:
                        self.err("bid.cohort_only_flag", f"{path}.conditions.cohort_conditions_vary", "cohort_conditions_vary is cohort-only.", event_id=eid)
                until = spec.parse_iso_date(ev.get("conditions", {}).get("diligence_until"))
                if until and d_from and until < d_from:
                    self.err("bid.diligence_dates", f"{path}.conditions.diligence_until",
                             "Remaining diligence cannot end before the offer.", event_id=eid)
                if _str(ev.get("alternative_to")):
                    alt_refs.append((path, eid, ev))
                if not is_cohort:
                    for field_name, code in ev.get("conditions", {}).items():
                        if code == "varies":
                            self.err("bid.cohort_only_value", f"{path}.conditions.{field_name}", "Only a cohort can report varying conditions.", event_id=eid)
                    if ev.get("stock", {}).get("kind") == "varies":
                        self.err("bid.cohort_only_value", f"{path}.stock.kind", "Only a cohort can report a varying stock share.", event_id=eid)
                if et == "other_scope_bid" and "max_value" in ev.get("cvr", {}):
                    self.err("bid.partial_cvr", f"{path}.cvr.max_value", "Do not assign whole-company per-share contingent value to other scope.", event_id=eid)
                if proc_id and pid and isinstance(ev.get("conditions"), dict) and _str(ev["conditions"].get("exclusivity")) in {"requested", "required"} and eid:
                    bid_excl_reqs[(proc_id, pid, d_from if d_from == d_to else None)] = eid
                if et == "merger_agreement_signed" and ev.get("partial_signing") is not True and stage == "pre":
                    self.err("round.signing_in_pre", f"{path}.stage", "Whole-company merger_agreement_signed is forbidden in stage 'pre'.", event_id=eid)
            elif valid_et and et in spec.EXIT_EVENT_TYPES:
                ib = ev.get("inferred_basis")
                if ib and spec.INFERRED_BASIS_TO_EVENT_TYPE.get(ib) != et:
                    self.err("exit.inferred_basis_mismatch", f"{path}.inferred_basis", f"Basis {ib!r} does not match {et!r}.", event_id=eid)
            elif valid_et and et == "bidding_group_changed" and isinstance(ev.get("group_change"), dict):
                gc = ev["group_change"]
                f_ids = check_party_fks(gc.get("from_party_ids"), f"{path}.group_change.from_party_ids", eid, ban_partial=True)
                t_ids = check_party_fks(gc.get("to_party_ids"), f"{path}.group_change.to_party_ids", eid, ban_partial=True)
                if t_ids and pid and pid != t_ids[0]:
                    self.err("group_change.party_id_mismatch", f"{path}.party_id", f"party_id ({pid!r}) must equal to_party_ids[0] ({t_ids[0]!r}).", event_id=eid)
            elif valid_et and et == "differential_info":
                rec_s = set(check_party_fks(ev.get("recipient_party_ids"), f"{path}.recipient_party_ids", eid, ban_partial=True))
                exc_s = set(check_party_fks(ev.get("excluded_party_ids"), f"{path}.excluded_party_ids", eid, ban_partial=True))
                if rec_s & exc_s:
                    self.err("differential_info.overlap", path, f"recipient_party_ids and excluded_party_ids overlap on {sorted(rec_s & exc_s)}.", event_id=eid)
            elif valid_et and et == "deadline":
                if "last_late_bid_date" in ev and _str(ev.get("deadline_outcome")) != "extended_late_bid":
                    self.err("deadline.last_late_bid_date_forbidden", f"{path}.last_late_bid_date", "last_late_bid_date requires deadline_outcome=='extended_late_bid'.", event_id=eid)
            elif valid_et and et == "exclusivity_changed" and proc_id and pid and _str(ev.get("exclusivity_action")) == "requested":
                excl_reqs.append((path, proc_id, pid, d_from if d_from == d_to else None, eid))

            if valid_proc and proc_id and valid_et and et is not None:
                sequence = proc_by_id[proc_id]["process_num"]
                if sequence < last_process or proc_id in terminated:
                    self.err("process.order", path, "An event cannot return to a completed sale process.", event_id=eid)
                if et == "process_restarted":
                    if sequence == 1 or proc_id in restarted:
                        self.err("process.restart", path, "Record one restart per later process.", event_id=eid)
                    restarted.add(proc_id)
                last_process = sequence
                if et == "process_terminated":
                    terminated.add(proc_id)
                elif et == "merger_agreement_signed" and not ev.get("partial_signing"):
                    proc_signed.add(proc_id)
                if d_to is not None and spec.sale_activity(ev):
                    proc_first_date.setdefault(proc_id, (d_to, eid or f"#{idx + 1}"))
                if et == "deadline_set" and d_from is not None:
                    prev_d = round_last_date.get((proc_id, rid)) if rid else proc_last_date_any.get(proc_id)
                    if prev_d is not None and (d_from - prev_d).days >= 30:
                        self.warn("round.deadline_set_gap_30d", path, f"deadline_set follows a {(d_from - prev_d).days}-day gap (>=30d) since {prev_d}.", event_id=eid)
                if stage != "post":
                    if et == "exclusivity_changed" and _str(ev.get("exclusivity_action")) == "granted":
                        if proc_id not in procs_with_final:
                            self.warn("round.exclusivity_without_final_round", path, "Exclusivity granted before a final round in this stage.", event_id=eid)
                        if pid and not is_target:
                            proc_last_excl_grantee[proc_id] = pid
                    elif et == "other_material_event" and _str(ev.get("material_kind")) == "preferred_bidder":
                        if proc_id not in procs_with_final:
                            self.warn("round.exclusivity_without_final_round", path, "Preferred bidder chosen before a final round in this stage.", event_id=eid)
                    if et == "exclusivity_changed" and _str(ev.get("exclusivity_action")) == "ended" and rid:
                        round_excl_ended[(proc_id, rid)] = pid if (pid and not is_target) else proc_last_excl_grantee.get(proc_id)
                    elif rid and (proc_id, rid) in round_excl_ended and et in {"contact", "target_interest", "nda_signed", "stage_admission"} and role in spec.BIDDER_ROLES and pid:
                        ended_p = round_excl_ended[(proc_id, rid)]
                        if ended_p is None or pid != ended_p:
                            self.warn("round.post_exclusivity_outreach_same_round", path, f"Outreach ({et}) to {pid!r} in round {rid!r} follows exclusivity_changed(ended).", event_id=eid)
                if d_to is not None and spec.sale_activity(ev):
                    proc_last_date_any[proc_id] = d_to
                    if rid:
                        round_last_date[(proc_id, rid)] = d_to

        for path, eid, ev in alt_refs:
            ref = ev["alternative_to"]
            tgt = event_by_id.get(ref)
            if (not tgt or tgt["event_type"] not in spec.BID_EVENT_TYPES
                    or event_idx_by_id[ref] >= event_idx_by_id[eid]
                    or any(tgt.get(k) != ev.get(k) for k in ("process_id", "round_id", "stage", "party_id"))):
                self.err("fk.alternative_to", f"{path}.alternative_to", "Use an earlier alternative from the same bidder, process and stage.", event_id=eid)
                continue
            _, a, b = ev_dates[event_idx_by_id[ref]]
            _, c, d = ev_dates[event_idx_by_id[eid]]
            if (a and d and a > d) or (b and c and b < c):
                self.err("bid.alternative_dates", path, "Simultaneous alternatives have disjoint dates.", event_id=eid)

        # Reuse the same participation history for departures and standing prices.
        # Replaying an invalid group size would invent how many bidders left.
        links = any(e.get("reaffirms_prior") or e.get("same_offer_as") or e.get("alternative_to") for e in events)
        part = None
        if (links or any(e["event_type"] in spec.EXIT_EVENT_TYPES | {"re_entered"} for e in events)) and not missing_party and not any(
            err.code.startswith("count.") or err.code in {"id.duplicate", "fk.process_id", "fk.round_id", "fk.round_process_mismatch"}
            for err in self.errors
        ):
            part = synthesize_exits(self.data, deal.get("slug") or "unknown-deal")
            for flag in part.audit.flags:
                if flag["code"] in {"block.bid_after_exit", "block.reentry_without_exit"}:
                    # Only a departure the reader recorded is the reader's to repair. The program can infer one wrongly.
                    row = part.events[part.eid_to_row[flag["event_id"]] - 1]
                    authored = row["event_type"] == "re_entered" or any(
                        e["event_type"] in spec.EXIT_EVENT_TYPES and e["party_id"] == row["party_id"]
                        and e["process_id"] == row["process_id"] for e in events[:event_idx_by_id.get(row["id"], 0)])
                    if row["id"] in event_by_id and authored:
                        self.err(flag["code"], f"events[{event_idx_by_id[row['id']]}]", flag["message"], event_id=row["id"])
                    continue
                if flag["code"] not in {"block.exit_no_entry", "block.duplicate_exit", "block.cohort_overcount", "block.participation_underflow"}:
                    continue
                # A group exit may be counted at an earlier cutoff or expanded by name.
                # Point to the report that supplied the count, never to an inferred row.
                row = part.events[part.eid_to_row[flag["event_id"]] - 1]
                eid = row.get("_superseded_event_id") or row.get("_source_event_id") or row["id"]
                if eid in event_by_id and event_by_id[eid]["event_type"] in spec.EXIT_EVENT_TYPES:
                    self.err(flag["code"], f"events[{event_idx_by_id[eid]}]", flag["message"], event_id=eid)

        if links:
            resolved = (spec.resolve_bid_terms(part.events, status_at=part.status_at, deal=deal)
                        if part else spec.resolve_bid_terms(events))
            for eid, terms in resolved.items():
                if terms.get("error"):
                    self.err(terms["error"], f"events[{event_idx_by_id[eid]}]", terms["message"], event_id=eid)

        def deadline_error(index: int, code: str, message: str) -> None:
            self.err(code, f"events[{index}]", message, event_id=events[index]["id"])

        def deadline_warning(index: int, code: str, message: str) -> None:
            self.warn(code, f"events[{index}]", message, event_id=events[index]["id"])

        for scope in request_schedule(events, error=deadline_error, warn=deadline_warning):
            setting = events[scope.setting_index]
            due = spec.parse_iso_date(setting.get("due_date"))
            if scope.reached_index is not None:
                if due and filing_date and due > filing_date:
                    deadline_error(scope.reached_index, "date.after_filing", "The due date falls after the filing. Keep only the advance notice.")
            elif not scope.superseded and due and filing_date and due <= filing_date:
                self.warn("deadline.unresolved", f"events[{scope.setting_index}]", "No reported outcome or revision for this bid request.", event_id=setting["id"])
        for path, proc_id, pid, day, eid in excl_reqs:
            if day is not None and (proc_id, pid, day) in bid_excl_reqs:
                self.warn("exclusivity.duplicate_request", path, f"exclusivity_changed(requested) duplicates bid {bid_excl_reqs[(proc_id, pid, day)]!r}.", event_id=eid)
        for pid, ets in party_events.items():
            pt = party_by_id.get(pid, {})
            if pt.get("scope_only_partial") is not True and "other_scope_bid" in ets and not (ets & spec.WHOLE_BID_EVENT_TYPES) and (ets - {"other_scope_bid"}) and pid not in party_pivoted:
                self.warn("domain.partial_only_unflagged", f"parties[{pid}]", f"Party {pid!r} has other_scope_bid and non-partial events with zero whole-company bids.")

        for pid, proc in proc_by_id.items():
            if pid not in used_procs:
                self.err("process.unused", f"processes[{pid}]", f"Process {pid!r} has zero events.")
            if proc["process_num"] > 1 and pid not in restarted:
                self.err("process.restart_missing", f"processes[{pid}]", "Record the target action that restarted the sale.")
            if _str(proc.get("restart_basis")) == "lapse_inferred":
                last_d = spec.parse_iso_date(proc.get("last_acquirer_contact_date"))
                r_info = proc_first_date.get(pid)
                if last_d is not None and r_info is not None and (r_info[0] - last_d).days < 90:
                    self.err("process.lapse_under_90_days", f"processes[{pid}].last_acquirer_contact_date", f"lapse_inferred gap from {last_d} to {r_info[0]} is {(r_info[0] - last_d).days}d (< 90).", event_id=r_info[1])
        for pid, rnums in rounds_by_proc.items():
            if rnums != list(range(1, len(rnums) + 1)):
                self.err("rounds.num_sequence", f"events[process={pid}]", f"round_num in {pid!r} must be consecutive 1..{len(rnums)}; got {rnums}.")
        for pid in party_by_id:
            if pid not in used_parties:
                self.warn("party.unused", f"parties[{pid}]", f"Party {pid!r} is never referenced in events[].")

        if whole_bids == 0 and "non_whole_scope_note" not in deal:
            self.err("deal.non_whole_scope_required", "deal.non_whole_scope_note", "deal.non_whole_scope_note required when zero whole-company bids exist.")
        elif whole_bids > 0 and "non_whole_scope_note" in deal:
            self.err("deal.non_whole_scope_forbidden", "deal.non_whole_scope_note", "deal.non_whole_scope_note must be omitted when whole-company bids exist.")

        q_seen: set[str] = set()
        sub_q, proc_q = 0, 0
        for idx, q in enumerate(self.data.get("questions") or () if isinstance(self.data.get("questions"), list) else ()):
            if not isinstance(q, dict):
                continue
            qid, qkind = _str(q.get("id")), _str(q.get("kind"))
            if qid:
                if qid in q_seen:
                    self.err("id.duplicate", f"questions[{idx}].id", f"Duplicate question id {qid!r}.")
                q_seen.add(qid)
            sub_q += int(qkind == "substantive")
            proc_q += int(qkind == "process")
            if isinstance(q.get("event_ids"), list):
                for k, ref in enumerate(q["event_ids"]):
                    if isinstance(ref, str) and ref not in event_by_id:
                        self.err("fk.event_id", f"questions[{idx}].event_ids[{k}]", f"Unknown event_id {ref!r}.")
            if "event_ids" not in q and "omitted_source_ref" not in q:
                self.warn("questions.no_anchor", f"questions[{idx}]", "Question has neither event_ids nor omitted_source_ref.")
        if sub_q > spec.SUBSTANTIVE_QUESTION_CAP:
            self.err("questions.substantive_cap", "questions", f"Found {sub_q} substantive questions (max {spec.SUBSTANTIVE_QUESTION_CAP}).")
        trigger5 = any(r["opening_trigger"] in spec.PROCESS_QUESTION_TRIGGERS for r in round_by_id.values())
        if (len(proc_by_id) > 1 or trigger5 or inferred_openings) and proc_q == 0:
            self.warn("questions.process_missing", "questions", "Multiple processes, post-exclusivity/pause reopen, or inferred round opening with no kind=='process' question.")


# Public validation entry points
def validate_ledger(
    data: Any,
    *,
    filing_path: Path | str | None = None,
    date_filed: str | None = None,
    filing_texts: tuple[str, ...] | None = None,
    input_path: Path | str | None = None,
    repo_root: Path = spec.REPO_ROOT,
) -> ValidationReport:
    """Validate an in-memory ``ledger-json-v2`` dict (optionally verifying quotes against HTML)."""
    in_str, fil_str = (str(input_path) if input_path is not None else None), (str(filing_path) if filing_path is not None else None)
    if filing_texts is None and filing_path is not None:
        try:
            filing_texts = load_filing_texts(filing_path)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return ValidationReport(
                schema_version=spec.SCHEMA_VERSION, ok=False, fatal=True, status="error",
                input_path=in_str, filing_path=fil_str,
                mechanical_errors=[ValidationIssue("error", "mechanical", "input.filing_unreadable", "$", f"Could not parse filing HTML: {type(exc).__name__}: {exc}")],
            )
    return LedgerValidator(data, filing_texts=filing_texts, input_path=in_str, filing_path=fil_str,
                           date_filed=date_filed, repo_root=repo_root).run()


def validate_file(
    json_path: Path | str,
    *,
    filing_path: Path | str | None = None,
    date_filed: str | None = None,
    filing_texts: tuple[str, ...] | None = None,
    out_dir: Path | str | None = None,
    report_path: Path | str | None = None,
    mechanical_errors_path: Path | str | None = None,
) -> ValidationReport:
    """Load and validate a ``ledger-json-v2`` file, optionally emitting reports."""
    path, fil_str = Path(json_path), (str(filing_path) if filing_path is not None else None)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        report = ValidationReport(
            schema_version=spec.SCHEMA_VERSION, ok=False, fatal=True, status="error", input_path=str(path), filing_path=fil_str,
            mechanical_errors=[ValidationIssue("error", "mechanical", "input.file_unreadable", "$", f"Could not read JSON file: {type(exc).__name__}: {exc}")],
        )
    except json.JSONDecodeError as exc:
        report = ValidationReport(
            schema_version=spec.SCHEMA_VERSION, ok=False, fatal=True, status="error", input_path=str(path), filing_path=fil_str,
            mechanical_errors=[ValidationIssue("error", "mechanical", "input.json_invalid", "$", f"Invalid JSON syntax at line {exc.lineno}, column {exc.colno}: {exc.msg}")],
        )
    else:
        report = validate_ledger(data, filing_path=filing_path, filing_texts=filing_texts,
                                 date_filed=date_filed, input_path=path)

    if out_dir is not None:
        out = Path(out_dir)
        report.write_report(out / "validation_report.json")
        report.write_mechanical_errors(out / "mechanical_errors.json")
    if report_path is not None:
        report.write_report(report_path)
    if mechanical_errors_path is not None:
        report.write_mechanical_errors(mechanical_errors_path)
    return report
