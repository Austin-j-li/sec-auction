"""Strict Layer 1 validator for ``ledger-json-v1`` deal ledgers.

Pure Python stdlib + BeautifulSoup4 (zero third-party ``jsonschema`` dependency).
Checks structure, strict sparsity, exact-date shorthand, single-unit count omission,
``same_offer_as`` inheritance equality, foreign-key integrity, domain invariants,
chronology, and contiguous verbatim quote grounding against the SEC filing HTML.

Cleanly separates repairable mechanical errors (emitted to ``mechanical_errors.json``
for ``run_model.py --repair-from``) from advisory/semantic warnings.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from . import spec
from .normalize import normalize


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ValidationIssue:
    """Single validation finding (mechanical error or semantic/advisory warning)."""

    severity: str  # "error" | "warning"
    category: str  # "mechanical" | "semantic"
    code: str
    path: str
    message: str
    event_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "severity": self.severity,
            "category": self.category,
            "code": self.code,
            "path": self.path,
            "message": self.message,
        }
        if self.event_id is not None:
            out["event_id"] = self.event_id
        return out


@dataclass(frozen=True)
class QuoteStats:
    """Summary of verbatim quote grounding against the SEC filing HTML."""

    checked: bool
    total_events: int
    matched: int
    unmatched: int

    @property
    def match_rate(self) -> float | None:
        if not self.checked or self.total_events == 0:
            return None
        return self.matched / self.total_events

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "total_events": self.total_events,
            "matched": self.matched,
            "unmatched": self.unmatched,
            "match_rate": round(self.match_rate, 6) if self.match_rate is not None else None,
        }


@dataclass
class ValidationReport:
    """Structured result of Layer 1 validation."""

    schema_version: str = spec.SCHEMA_VERSION
    ok: bool = True
    fatal: bool = False
    status: str = "pass"
    input_path: str | None = None
    filing_path: str | None = None
    mechanical_errors: list[ValidationIssue] = field(default_factory=list)
    semantic_warnings: list[ValidationIssue] = field(default_factory=list)
    quote_stats: QuoteStats = field(
        default_factory=lambda: QuoteStats(checked=False, total_events=0, matched=0, unmatched=0)
    )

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
            "schema_version": self.schema_version,
            "ok": self.ok,
            "fatal": self.fatal,
            "status": self.status,
            "input_path": self.input_path,
            "filing_path": self.filing_path,
            "summary": {
                "mechanical_errors": self.error_count,
                "semantic_warnings": self.warning_count,
                "total_issues": self.error_count + self.warning_count,
            },
            "quote_stats": self.quote_stats.to_dict(),
            "mechanical_errors": [issue.to_dict() for issue in self.mechanical_errors],
            "semantic_warnings": [issue.to_dict() for issue in self.semantic_warnings],
        }

    def to_mechanical_errors_dict(self) -> dict[str, Any]:
        """Emit mechanical-only report for ``run_model.py --repair-from``."""
        return {
            "schema_version": self.schema_version,
            "ok": self.ok,
            "fatal": self.fatal,
            "status": "error" if self.fatal else ("fail" if self.mechanical_errors else "pass"),
            "input_path": self.input_path,
            "filing_path": self.filing_path,
            "error_count": self.error_count,
            "quote_stats": self.quote_stats.to_dict(),
            "errors": [issue.to_dict() for issue in self.mechanical_errors],
        }

    def write_report(self, path: Path | str) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return out

    def write_mechanical_errors(self, path: Path | str) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(self.to_mechanical_errors_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return out


# ---------------------------------------------------------------------------
# Pure primitives & BS4 verbatim quote grounding
# ---------------------------------------------------------------------------
def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _str_or_none(value: Any) -> str | None:
    """A field's value if it is a string, else None.

    Wrong-typed fields are reported where they are checked; reading them through this
    keeps a list or dict from ever reaching a set or dict lookup and raising TypeError.
    """
    return value if isinstance(value, str) else None


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _word_count(value: str) -> int:
    cleaned = spec.normalize_contiguous(value)
    return len(cleaned.split()) if cleaned else 0


def _canonical_value(value: Any) -> Any:
    """Normalize numeric types (int vs float) and strings for exact semantic equality."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return spec.normalize_contiguous(value)
    if isinstance(value, dict):
        return {k: _canonical_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_canonical_value(item) for item in value]
    return value


def _terms_equal(a: Any, b: Any) -> bool:
    return _canonical_value(a) == _canonical_value(b)


def load_filing_texts(filing_path: Path | str) -> tuple[str, ...]:
    """Parse an SEC HTML filing with BeautifulSoup into contiguous normalized renderings.

    Emits both DOM renderings (``get_text(" ")`` and ``get_text("")``, after
    decomposing ``script``, ``style``, and ``noscript``) matching the cockpit
    quote locator.
    """
    path = Path(filing_path)
    raw = path.read_bytes()
    soup = BeautifulSoup(raw, "html.parser")
    for element in soup(["script", "style", "noscript"]):
        element.decompose()
    renderings = (
        spec.normalize_contiguous(soup.get_text(" ")),
        spec.normalize_contiguous(soup.get_text("")),
    )
    texts = tuple(dict.fromkeys(t for t in renderings if t))
    if not texts:
        raise ValueError("parsed filing contains no text")
    return texts


def quote_in_filing(quote: str, filing_texts: tuple[str, ...]) -> bool:
    """Return True iff normalized ``quote`` occurs as one contiguous substring in ``filing_texts``."""
    norm = spec.normalize_contiguous(quote)
    if not norm:
        return False
    return any(norm in text for text in filing_texts)


# ---------------------------------------------------------------------------
# Validator engine
# ---------------------------------------------------------------------------
class LedgerValidator:
    """Stateful single-pass/cross-table validator for one ``ledger-json-v1`` document."""

    def __init__(
        self,
        data: Any,
        *,
        filing_texts: tuple[str, ...] | None = None,
        input_path: str | None = None,
        filing_path: str | None = None,
    ) -> None:
        self.data = normalize(data)
        self.filing_texts = filing_texts
        self.input_path = input_path
        self.filing_path = filing_path
        self.mechanical_errors: list[ValidationIssue] = []
        self.semantic_warnings: list[ValidationIssue] = []
        self.quotes_total = 0
        self.quotes_matched = 0
        self.quotes_unmatched = 0

    def err(self, code: str, path: str, message: str, *, event_id: str | None = None) -> None:
        self.mechanical_errors.append(
            ValidationIssue("error", "mechanical", code, path, message, event_id=event_id)
        )

    def warn(self, code: str, path: str, message: str, *, event_id: str | None = None) -> None:
        self.semantic_warnings.append(
            ValidationIssue("warning", "semantic", code, path, message, event_id=event_id)
        )

    # ---- generic object/field helpers ----
    def _check_additional_and_required(
        self,
        obj: dict[str, Any],
        path: str,
        allowed: frozenset[str],
        required: frozenset[str],
        *,
        event_id: str | None = None,
    ) -> None:
        for key in sorted(set(obj) - allowed):
            self.err(
                "schema.additional_property",
                f"{path}.{key}" if path != "$" else key,
                f"Unknown property {key!r} is not allowed here.",
                event_id=event_id,
            )
        for key in sorted(required - set(obj)):
            self.err(
                "schema.required",
                f"{path}.{key}" if path != "$" else key,
                f"Required property {key!r} is missing.",
                event_id=event_id,
            )

    def _check_nonempty_str(
        self, value: Any, path: str, *, pattern: Any = None, label: str = "value", event_id: str | None = None
    ) -> bool:
        if not isinstance(value, str):
            self.err("schema.type", path, f"Expected non-empty string for {label}; got {type(value).__name__}.", event_id=event_id)
            return False
        if not value.strip():
            self.err("schema.type", path, f"Expected non-empty string for {label}; got blank string.", event_id=event_id)
            return False
        if pattern is not None and not pattern.fullmatch(value):
            self.err("schema.pattern", path, f"Invalid {label} {value!r}; expected pattern {pattern.pattern!r}.", event_id=event_id)
            return False
        return True

    def _check_iso_date(self, value: Any, path: str, *, event_id: str | None = None) -> dt.date | None:
        if not isinstance(value, str):
            self.err("date.invalid", path, f"Expected ISO date string YYYY-MM-DD; got {type(value).__name__}.", event_id=event_id)
            return None
        if not value.strip():
            self.err("date.invalid", path, "Expected ISO date string YYYY-MM-DD; got blank string.", event_id=event_id)
            return None
        parsed = spec.parse_iso_date(value)
        if parsed is None:
            self.err("date.invalid", path, f"Invalid calendar ISO date {value!r}; expected YYYY-MM-DD.", event_id=event_id)
            return None
        return parsed

    def _check_enum(
        self, value: Any, allowed: tuple[str, ...] | frozenset[str], path: str, *, label: str = "value", event_id: str | None = None
    ) -> bool:
        if not isinstance(value, str):
            self.err("schema.type", path, f"Expected string enum for {label}; got {type(value).__name__}.", event_id=event_id)
            return False
        if not value.strip():
            self.err("schema.enum", path, f"Blank value for {label}; expected one of {list(allowed)}.", event_id=event_id)
            return False
        if value not in allowed:
            self.err(
                "schema.enum",
                path,
                f"Invalid {label} {value!r}; expected one of {list(allowed)}.",
                event_id=event_id,
            )
            return False
        return True

    def _check_true_flag(self, value: Any, path: str, *, event_id: str | None = None) -> bool:
        if value is not True:
            self.err(
                "schema.type",
                path,
                f"Expected boolean true when present; got {value!r}.",
                event_id=event_id,
            )
            return False
        return True

    def _check_str_list(
        self,
        value: Any,
        path: str,
        *,
        pattern: Any = None,
        unique: bool = False,
        label: str = "item",
        event_id: str | None = None,
    ) -> list[str]:
        if not isinstance(value, list):
            self.err("schema.type", path, f"Expected array of {label}s; got {type(value).__name__}.", event_id=event_id)
            return []
        result: list[str] = []
        seen: set[str] = set()
        for idx, item in enumerate(value):
            item_path = f"{path}[{idx}]"
            if self._check_nonempty_str(item, item_path, pattern=pattern, label=label, event_id=event_id):
                if unique and item in seen:
                    self.err("schema.duplicate_item", item_path, f"Duplicate {label} {item!r}.", event_id=event_id)
                else:
                    seen.add(item)
                    result.append(item)
        return result

    # ---- Step 1: Table validators ----
    def _check_deal(self, deal: Any) -> dt.date | None:
        if not isinstance(deal, dict):
            self.err("schema.type", "deal", f"Expected object for 'deal'; got {type(deal).__name__}.")
            return None
        self._check_additional_and_required(deal, "deal", spec.DEAL_FIELDS, spec.DEAL_REQUIRED_FIELDS)

        if "slug" in deal:
            self._check_nonempty_str(deal["slug"], "deal.slug", pattern=spec.SLUG_RE, label="slug")
        for field_name in (
            "target_name",
            "target_short_name",
            "acquirer_type_note",
            "agreed_consideration",
            "filing_type",
            "background_pages",
            "earlier_approaches",
            "non_whole_scope_note",
            "price_unit_note",
            "account",
        ):
            if field_name in deal:
                self._check_nonempty_str(deal[field_name], f"deal.{field_name}", label=field_name)

        if "acquirer_id" in deal:
            self._check_nonempty_str(deal["acquirer_id"], "deal.acquirer_id", pattern=spec.PARTY_ID_RE, label="acquirer_id")

        if "agreed_upfront_price" in deal:
            v = deal["agreed_upfront_price"]
            if not _is_number(v) or float(v) <= 0:
                self.err("schema.number_range", "deal.agreed_upfront_price", f"Must be a positive finite number; got {v!r}.")

        if "agreed_stock_pct" in deal:
            v = deal["agreed_stock_pct"]
            if not _is_number(v) or not (0.0 <= float(v) <= 100.0):
                self.err("schema.number_range", "deal.agreed_stock_pct", f"Must be a finite number in [0, 100]; got {v!r}.")

        if "agreed_cvr_max" in deal:
            v = deal["agreed_cvr_max"]
            if not _is_number(v) or float(v) <= 0:
                self.err("schema.number_range", "deal.agreed_cvr_max", f"Must be a positive finite number; got {v!r}.")

        filing_date = self._check_iso_date(deal["filing_date"], "deal.filing_date") if "filing_date" in deal else None
        signed_date = self._check_iso_date(deal["signed_date"], "deal.signed_date") if "signed_date" in deal else None
        announced_date = self._check_iso_date(deal["announced_date"], "deal.announced_date") if "announced_date" in deal else None

        if filing_date and signed_date and signed_date > filing_date:
            self.warn("date.signed_after_filing", "deal.signed_date", f"signed_date ({signed_date}) is after filing_date ({filing_date}).")
        if filing_date and announced_date and announced_date > filing_date:
            self.warn("date.announced_after_filing", "deal.announced_date", f"announced_date ({announced_date}) is after filing_date ({filing_date}).")

        if "currency" in deal:
            self._check_nonempty_str(deal["currency"], "deal.currency", pattern=spec.CURRENCY_RE, label="currency")

        if "price_unit" in deal:
            self._check_enum(deal["price_unit"], spec.PRICE_UNITS, "deal.price_unit", label="price_unit")

        if isinstance(deal.get("account"), str) and deal["account"].strip() and _word_count(deal["account"]) < 15:
            self.warn("deal.account_short", "deal.account", "Deal account is very short (<15 words); aim for 4-6 plain-English sentences.")

        return filing_date

    def _check_processes(self, processes: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(processes, list):
            self.err("schema.type", "processes", f"Expected array for 'processes'; got {type(processes).__name__}.")
            return {}
        by_id: dict[str, dict[str, Any]] = {}
        nums: list[int] = []
        for idx, proc in enumerate(processes):
            path = f"processes[{idx}]"
            if not isinstance(proc, dict):
                self.err("schema.type", path, f"Expected object; got {type(proc).__name__}.")
                continue
            self._check_additional_and_required(proc, path, spec.PROCESS_FIELDS, spec.PROCESS_REQUIRED_FIELDS)

            pid = proc.get("id")
            if "id" in proc and self._check_nonempty_str(pid, f"{path}.id", pattern=spec.PROCESS_ID_RE, label="process id"):
                if pid in by_id:
                    self.err("id.duplicate", f"{path}.id", f"Duplicate process id {pid!r}.")
                else:
                    by_id[pid] = proc

            pnum = proc.get("process_num")
            if "process_num" in proc:
                if not _is_int(pnum) or pnum < 1:
                    self.err("schema.type", f"{path}.process_num", f"process_num must be an integer >= 1; got {pnum!r}.")
                else:
                    nums.append(pnum)

            restart_basis = proc.get("restart_basis")
            if "restart_basis" in proc:
                self._check_enum(restart_basis, spec.RESTART_BASES, f"{path}.restart_basis", label="restart_basis")
            if _is_int(pnum):
                if pnum >= 2 and "restart_basis" not in proc:
                    self.err("process.restart_basis_required", f"{path}.restart_basis", "restart_basis is required when process_num >= 2.")
                elif pnum == 1 and "restart_basis" in proc:
                    self.err("process.restart_basis_forbidden", f"{path}.restart_basis", "restart_basis is forbidden on process 1.")

            if "last_acquirer_contact_date" in proc:
                self._check_iso_date(proc["last_acquirer_contact_date"], f"{path}.last_acquirer_contact_date")
                if pnum == 1:
                    self.err(
                        "process.last_contact_forbidden",
                        f"{path}.last_acquirer_contact_date",
                        "last_acquirer_contact_date is forbidden on process 1.",
                    )
            elif restart_basis == "lapse_inferred":
                self.err(
                    "process.last_contact_required",
                    f"{path}.last_acquirer_contact_date",
                    "last_acquirer_contact_date is required when restart_basis == 'lapse_inferred'.",
                )

            if "initiation_note" in proc:
                self._check_nonempty_str(proc["initiation_note"], f"{path}.initiation_note", label="initiation_note")

        if nums and nums != list(range(1, len(nums) + 1)):
            self.err(
                "process.sequence",
                "processes",
                f"process_num values must be consecutive 1..{len(nums)} in order; found {nums}.",
            )
        return by_id

    def _check_rounds(
        self, rounds: Any, process_by_id: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        if rounds is None:
            return {}
        if not isinstance(rounds, list):
            self.err("schema.type", "rounds", f"Expected array for 'rounds'; got {type(rounds).__name__}.")
            return {}

        by_id: dict[str, dict[str, Any]] = {}
        by_process: dict[str, list[int]] = defaultdict(list)
        seen_keys: set[tuple[str, int]] = set()
        order_keys: list[tuple[int, int]] = []

        for idx, rnd in enumerate(rounds):
            path = f"rounds[{idx}]"
            if not isinstance(rnd, dict):
                self.err("schema.type", path, f"Expected object; got {type(rnd).__name__}.")
                continue
            self._check_additional_and_required(rnd, path, spec.ROUND_FIELDS, spec.ROUND_REQUIRED_FIELDS)

            rid = rnd.get("id")
            if "id" in rnd and self._check_nonempty_str(rid, f"{path}.id", pattern=spec.ROUND_ID_RE, label="round id"):
                if rid in by_id:
                    self.err("id.duplicate", f"{path}.id", f"Duplicate round id {rid!r}.")
                else:
                    by_id[rid] = rnd

            pid = rnd.get("process_id")
            valid_pid = False
            if "process_id" in rnd and self._check_nonempty_str(pid, f"{path}.process_id", pattern=spec.PROCESS_ID_RE, label="process_id"):
                if pid not in process_by_id:
                    self.err("fk.process_id", f"{path}.process_id", f"Unknown process_id {pid!r}.")
                else:
                    valid_pid = True

            rnum = rnd.get("round_num")
            valid_rnum = False
            if "round_num" in rnd:
                if not _is_int(rnum) or rnum < 1:
                    self.err("schema.type", f"{path}.round_num", f"round_num must be an integer >= 1; got {rnum!r}.")
                else:
                    valid_rnum = True

            if valid_pid and valid_rnum:
                key = (pid, rnum)
                if key in seen_keys:
                    self.err("rounds.duplicate_key", path, f"Duplicate round ({pid}, round_num={rnum}).")
                else:
                    seen_keys.add(key)
                    by_process[pid].append(rnum)
                    pnum = process_by_id[pid].get("process_num")
                    if _is_int(pnum):
                        order_keys.append((pnum, rnum))

            if "opening_trigger" in rnd:
                self._check_enum(rnd["opening_trigger"], spec.ROUND_OPENING_TRIGGERS, f"{path}.opening_trigger", label="opening_trigger")
            if "finality" in rnd:
                self._check_enum(rnd["finality"], spec.FINALITIES, f"{path}.finality", label="finality")
            for field_name in ("how_opened_note", "how_ended_note", "reported_admitted_note"):
                if field_name in rnd:
                    self._check_nonempty_str(rnd[field_name], f"{path}.{field_name}", label=field_name)

        for pid, rnums in by_process.items():
            expected = list(range(1, len(rnums) + 1))
            if sorted(rnums) != expected:
                self.err(
                    "rounds.sequence",
                    "rounds",
                    f"round_num values for process {pid!r} must be consecutive 1..{len(rnums)}; found {rnums}.",
                )
        if order_keys and order_keys != sorted(order_keys):
            self.err("rounds.order", "rounds", "Rounds must be ordered by (process_num, round_num).")
        return by_id

    def _check_parties(self, parties: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(parties, list):
            self.err("schema.type", "parties", f"Expected array for 'parties'; got {type(parties).__name__}.")
            return {}
        by_id: dict[str, dict[str, Any]] = {}
        for idx, party in enumerate(parties):
            path = f"parties[{idx}]"
            if not isinstance(party, dict):
                self.err("schema.type", path, f"Expected object; got {type(party).__name__}.")
                continue
            self._check_additional_and_required(party, path, spec.PARTY_FIELDS, spec.PARTY_REQUIRED_FIELDS)

            pid = party.get("id")
            valid_id = False
            if "id" in party and self._check_nonempty_str(pid, f"{path}.id", pattern=spec.PARTY_ID_RE, label="party id"):
                if pid in by_id:
                    self.err("id.duplicate", f"{path}.id", f"Duplicate party id {pid!r}.")
                else:
                    by_id[pid] = party
                    valid_id = True

            if "name" in party:
                self._check_nonempty_str(party["name"], f"{path}.name", label="party name")

            role = party.get("role")
            valid_role = "role" in party and self._check_enum(role, spec.PARTY_ROLES, f"{path}.role", label="role")

            if valid_id and valid_role:
                expected_prefix = spec.PARTY_ROLE_PREFIXES[role]
                if not pid.startswith(expected_prefix):
                    self.warn(
                        "party.id_prefix_role_mismatch",
                        f"{path}.id",
                        f"Party {pid!r} has role {role!r}; conventional prefix is {expected_prefix!r}.",
                    )

            bidder_type = party.get("bidder_type")
            if "bidder_type" in party:
                self._check_enum(bidder_type, spec.BIDDER_TYPES, f"{path}.bidder_type", label="bidder_type")
            if valid_role:
                if role in spec.BIDDER_ROLES and "bidder_type" not in party:
                    self.err("party.bidder_type_required", f"{path}.bidder_type", f"bidder_type is required for role {role!r}.")
                elif role not in spec.BIDDER_ROLES and "bidder_type" in party:
                    self.err("party.bidder_type_forbidden", f"{path}.bidder_type", f"bidder_type is forbidden for role {role!r}.")

            if "scope_only_partial" in party:
                self._check_true_flag(party["scope_only_partial"], f"{path}.scope_only_partial")
                if valid_role and role not in spec.BIDDER_ROLES:
                    self.err(
                        "party.scope_only_partial_role",
                        f"{path}.scope_only_partial",
                        f"scope_only_partial is allowed only for bidder/cohort roles; found {role!r}.",
                    )

            if "aliases" in party:
                self._check_str_list(party["aliases"], f"{path}.aliases", unique=True, label="alias")
            if "ownership" in party:
                self._check_enum(party["ownership"], spec.OWNERSHIP_TYPES, f"{path}.ownership", label="ownership")
            if "non_us" in party:
                self._check_true_flag(party["non_us"], f"{path}.non_us")
            if "advisers" in party:
                self._check_str_list(party["advisers"], f"{path}.advisers", unique=True, label="adviser")
                if valid_role and role in spec.ADVISER_ROLES:
                    self.err("party.advisers_forbidden", f"{path}.advisers", "advisers list is for bidders/activists, not target advisers.")

            if "type_bound_note" in party:
                self._check_nonempty_str(party["type_bound_note"], f"{path}.type_bound_note", label="type_bound_note")
                if valid_role and (role != "cohort" or bidder_type != "unknown"):
                    self.err(
                        "party.type_bound_note_scope",
                        f"{path}.type_bound_note",
                        "type_bound_note is allowed only for a cohort with bidder_type == 'unknown'.",
                    )

            if "adviser_client_note" in party:
                self._check_nonempty_str(party["adviser_client_note"], f"{path}.adviser_client_note", label="adviser_client_note")
                if valid_role and role not in spec.ADVISER_ROLES:
                    self.err(
                        "party.adviser_client_note_scope",
                        f"{path}.adviser_client_note",
                        "adviser_client_note is allowed only for financial_adviser or legal_adviser roles.",
                    )

            if "note" in party:
                self._check_nonempty_str(party["note"], f"{path}.note", label="note")

        return by_id

    # ---- Payload sub-validators ----
    def _check_party_fk_list(
        self,
        raw: Any,
        path: str,
        party_by_id: dict[str, dict[str, Any]],
        *,
        allowed_roles: frozenset[str],
        forbid_partial: bool = True,
        event_id: str | None = None,
    ) -> list[str]:
        ids = self._check_str_list(raw, path, pattern=spec.PARTY_ID_RE, unique=True, label="party_id", event_id=event_id)
        valid: list[str] = []
        for idx, pid in enumerate(ids):
            item_path = f"{path}[{idx}]"
            party = party_by_id.get(pid)
            if party is None:
                self.err("fk.party_id", item_path, f"Unknown party_id {pid!r}.", event_id=event_id)
                continue
            role = _str_or_none(party.get("role"))
            if role not in allowed_roles:
                self.err(
                    "fk.party_role",
                    item_path,
                    f"Party {pid!r} has role {role!r}; expected one of {sorted(allowed_roles)}.",
                    event_id=event_id,
                )
            if forbid_partial and party.get("scope_only_partial") is True:
                self.err(
                    "domain.scope_only_partial",
                    item_path,
                    f"scope_only_partial party {pid!r} may appear ONLY on other_scope_bid events.",
                    event_id=event_id,
                )
            valid.append(pid)
        return valid

    def _check_count(
        self,
        count: Any,
        path: str,
        *,
        event_type: str,
        event_party_id: str | None,
        party_by_id: dict[str, dict[str, Any]],
        event_id: str | None,
    ) -> None:
        if not isinstance(count, dict):
            self.err("schema.type", path, f"Expected object for count; got {type(count).__name__}.", event_id=event_id)
            return
        self._check_additional_and_required(count, path, spec.COUNT_FIELDS, frozenset({"kind"}), event_id=event_id)

        kind = count.get("kind")
        valid_kind = "kind" in count and self._check_enum(kind, spec.COUNT_KINDS, f"{path}.kind", label="count.kind", event_id=event_id)

        n = count.get("n")
        lo = count.get("lo")
        hi = count.get("hi")
        if "n" in count and (not _is_int(n) or n < 1):
            self.err("schema.type", f"{path}.n", f"count.n must be an integer >= 1; got {n!r}.", event_id=event_id)
        if "lo" in count and (not _is_int(lo) or lo < 1):
            self.err("schema.type", f"{path}.lo", f"count.lo must be an integer >= 1; got {lo!r}.", event_id=event_id)
        if "hi" in count and (not _is_int(hi) or hi < 1):
            self.err("schema.type", f"{path}.hi", f"count.hi must be an integer >= 1; got {hi!r}.", event_id=event_id)

        if valid_kind:
            if kind in spec.COUNT_N_KINDS:
                if "n" not in count:
                    self.err("count.n_required", f"{path}.n", f"count.n is required for kind {kind!r}.", event_id=event_id)
                elif _is_int(n) and kind in spec.COUNT_N_MIN_TWO_KINDS and n < 2:
                    self.err("count.n_min", f"{path}.n", f"count.n must be >= 2 for kind {kind!r}; got {n}.", event_id=event_id)
                for bad in ("lo", "hi"):
                    if bad in count:
                        self.err("count.field_forbidden", f"{path}.{bad}", f"count.{bad} is forbidden for kind {kind!r}.", event_id=event_id)
            elif kind == "range":
                if "lo" not in count or "hi" not in count:
                    self.err("count.range_bounds_required", path, "count.lo and count.hi are both required for kind 'range'.", event_id=event_id)
                elif _is_int(lo) and _is_int(hi) and lo >= hi:
                    self.err("count.range_order", path, f"count.lo ({lo}) must be strictly less than count.hi ({hi}); use kind 'exact' if equal.", event_id=event_id)
                if "n" in count:
                    self.err("count.field_forbidden", f"{path}.n", "count.n is forbidden for kind 'range'.", event_id=event_id)
            else:
                for bad in ("n", "lo", "hi"):
                    if bad in count:
                        self.err("count.field_forbidden", f"{path}.{bad}", f"count.{bad} is forbidden for kind {kind!r}.", event_id=event_id)
                if kind == "cohort_remainder" and _str_or_none(event_type) not in spec.EXIT_EVENT_TYPES:
                    self.err(
                        "count.cohort_remainder_non_exit",
                        f"{path}.kind",
                        "count.kind == 'cohort_remainder' is allowed only on exit events.",
                        event_id=event_id,
                    )

        excl: list[str] = []
        incl: list[str] = []
        if "excluding_ids" in count:
            excl = self._check_party_fk_list(
                count["excluding_ids"],
                f"{path}.excluding_ids",
                party_by_id,
                allowed_roles=spec.BIDDER_ROLES,
                event_id=event_id,
            )
            if event_party_id and event_party_id in excl:
                self.err("count.self_reference", f"{path}.excluding_ids", "Cohort cannot exclude its own party_id.", event_id=event_id)
            if kind == "cohort_remainder":
                self.warn("count.remainder_excluding", f"{path}.excluding_ids", "excluding_ids is unnecessary on cohort_remainder.", event_id=event_id)
            if kind == "exact" and _is_int(n) and len(excl) > n:
                self.warn("count.excluding_exceeds_n", f"{path}.excluding_ids", f"excluding_ids ({len(excl)}) exceeds gross count n ({n}).", event_id=event_id)
        if "includes_ids" in count:
            incl = self._check_party_fk_list(
                count["includes_ids"],
                f"{path}.includes_ids",
                party_by_id,
                allowed_roles=frozenset({"bidder"}),
                event_id=event_id,
            )
        overlap = sorted(set(excl) & set(incl))
        if overlap:
            self.err("count.ids_overlap", path, f"Party ID(s) appear in both excluding_ids and includes_ids: {overlap}.", event_id=event_id)

        if "raw_phrase" in count:
            self._check_nonempty_str(count["raw_phrase"], f"{path}.raw_phrase", label="raw_phrase", event_id=event_id)

    def _check_upfront(self, upfront: Any, path: str, *, event_id: str | None) -> None:
        if not isinstance(upfront, dict):
            self.err("schema.type", path, f"Expected object for upfront; got {type(upfront).__name__}.", event_id=event_id)
            return
        self._check_additional_and_required(upfront, path, spec.UPFRONT_FIELDS, frozenset({"kind"}), event_id=event_id)
        kind = upfront.get("kind")
        if "kind" not in upfront or not self._check_enum(kind, spec.UPFRONT_KINDS, f"{path}.kind", label="upfront.kind", event_id=event_id):
            return

        for num_field in ("val", "lo", "hi"):
            if num_field in upfront:
                v = upfront[num_field]
                if not _is_number(v) or float(v) <= 0:
                    self.err("schema.number_range", f"{path}.{num_field}", f"upfront.{num_field} must be a positive finite number; got {v!r}.", event_id=event_id)

        expected = {"point": {"val"}, "range": {"lo", "hi"}, "lower_bound": {"lo"}, "upper_bound": {"hi"}}[kind]
        all_nums = {"val", "lo", "hi"}
        for req_f in sorted(expected):
            if req_f not in upfront:
                self.err("upfront.field_required", f"{path}.{req_f}", f"upfront.{req_f} is required for kind {kind!r}.", event_id=event_id)
        for forb_f in sorted(all_nums - expected):
            if forb_f in upfront:
                self.err("upfront.field_forbidden", f"{path}.{forb_f}", f"upfront.{forb_f} is forbidden for kind {kind!r}.", event_id=event_id)
        if kind == "range" and _is_number(upfront.get("lo")) and _is_number(upfront.get("hi")):
            if float(upfront["lo"]) >= float(upfront["hi"]):
                self.err(
                    "bid.upfront_range_order",
                    path,
                    f"upfront.lo ({upfront['lo']}) must be strictly less than upfront.hi ({upfront['hi']}); use kind 'point' if equal.",
                    event_id=event_id,
                )

    def _check_other_scope(self, other_scope: Any, path: str, *, event_id: str | None) -> None:
        if not isinstance(other_scope, dict):
            self.err("schema.type", path, f"Expected object for other_scope; got {type(other_scope).__name__}.", event_id=event_id)
            return
        self._check_additional_and_required(other_scope, path, spec.OTHER_SCOPE_FIELDS, spec.OTHER_SCOPE_FIELDS, event_id=event_id)
        for field_name in ("scope", "consideration"):
            if field_name in other_scope:
                self._check_nonempty_str(other_scope[field_name], f"{path}.{field_name}", label=field_name, event_id=event_id)

    def _check_stock(self, stock: Any, path: str, *, is_cohort: bool, event_id: str | None) -> None:
        if not isinstance(stock, dict):
            self.err("schema.type", path, f"Expected object for stock; got {type(stock).__name__}.", event_id=event_id)
            return
        self._check_additional_and_required(stock, path, spec.STOCK_FIELDS, frozenset({"kind"}), event_id=event_id)
        kind = stock.get("kind")
        if "kind" not in stock or not self._check_enum(kind, spec.STOCK_KINDS, f"{path}.kind", label="stock.kind", event_id=event_id):
            return

        for num_field in ("pct", "lo", "hi"):
            if num_field in stock:
                v = stock[num_field]
                if not _is_number(v) or not (0.0 <= float(v) <= 100.0):
                    self.err("schema.number_range", f"{path}.{num_field}", f"stock.{num_field} must be in [0, 100]; got {v!r}.", event_id=event_id)

        if kind == "exact":
            if "pct" not in stock:
                self.err("stock.field_required", f"{path}.pct", "stock.pct is required for kind 'exact'.", event_id=event_id)
            for bad in ("lo", "hi"):
                if bad in stock:
                    self.err("stock.field_forbidden", f"{path}.{bad}", f"stock.{bad} is forbidden for kind 'exact'.", event_id=event_id)
        elif kind == "range":
            if "lo" not in stock or "hi" not in stock:
                self.err("stock.field_required", path, "stock.lo and stock.hi are required for kind 'range'.", event_id=event_id)
            elif _is_number(stock.get("lo")) and _is_number(stock.get("hi")) and float(stock["lo"]) >= float(stock["hi"]):
                self.err("stock.range_order", path, f"stock.lo ({stock['lo']}) must be strictly less than stock.hi ({stock['hi']}).", event_id=event_id)
            if "pct" in stock:
                self.err("stock.field_forbidden", f"{path}.pct", "stock.pct is forbidden for kind 'range'.", event_id=event_id)
        else:
            for bad in ("pct", "lo", "hi"):
                if bad in stock:
                    self.err("stock.field_forbidden", f"{path}.{bad}", f"stock.{bad} is forbidden for kind {kind!r}.", event_id=event_id)
            if kind == "varies" and not is_cohort:
                self.err("domain.cohort_only", f"{path}.kind", "stock.kind == 'varies' is allowed only on cohort events.", event_id=event_id)

    def _check_cvr(
        self, cvr: Any, path: str, *, is_cohort: bool, event_type: str, event_id: str | None
    ) -> None:
        if not isinstance(cvr, dict):
            self.err("schema.type", path, f"Expected object for cvr; got {type(cvr).__name__}.", event_id=event_id)
            return
        self._check_additional_and_required(cvr, path, spec.CVR_FIELDS, frozenset({"terms"}), event_id=event_id)
        if "terms" in cvr:
            self._check_nonempty_str(cvr["terms"], f"{path}.terms", label="cvr.terms", event_id=event_id)

        has_max = "max_value" in cvr
        has_unq = "unquantified" in cvr
        if has_max == has_unq:
            self.err("cvr.value_or_unquantified", path, "cvr must contain exactly one of 'max_value' or 'unquantified': true.", event_id=event_id)
        if has_max:
            v = cvr["max_value"]
            if not _is_number(v) or float(v) <= 0:
                self.err("schema.number_range", f"{path}.max_value", f"cvr.max_value must be a positive finite number; got {v!r}.", event_id=event_id)
            if event_type == "other_scope_bid":
                self.err(
                    "bid.other_scope_cvr_value",
                    f"{path}.max_value",
                    "other_scope_bid cannot carry per-share cvr.max_value; use unquantified: true and put details in terms/other_scope.",
                    event_id=event_id,
                )
        if has_unq:
            self._check_true_flag(cvr["unquantified"], f"{path}.unquantified", event_id=event_id)

        if "cohort_partial" in cvr:
            self._check_true_flag(cvr["cohort_partial"], f"{path}.cohort_partial", event_id=event_id)
            if not is_cohort:
                self.err("domain.cohort_only", f"{path}.cohort_partial", "cvr.cohort_partial is allowed only on cohort events.", event_id=event_id)

    def _check_conditions(
        self, cond: Any, path: str, *, is_cohort: bool, event_id: str | None
    ) -> None:
        if not isinstance(cond, dict):
            self.err("schema.type", path, f"Expected object for conditions; got {type(cond).__name__}.", event_id=event_id)
            return
        self._check_additional_and_required(
            cond, path, spec.CONDITIONS_FIELDS, frozenset(spec.CONDITION_ENUM_FIELDS), event_id=event_id
        )
        for field_name, allowed in spec.CONDITION_ENUM_FIELDS.items():
            if field_name in cond:
                if self._check_enum(cond[field_name], allowed, f"{path}.{field_name}", label=f"conditions.{field_name}", event_id=event_id):
                    if cond[field_name] == "varies" and not is_cohort:
                        self.err(
                            "domain.cohort_only",
                            f"{path}.{field_name}",
                            f"conditions.{field_name} == 'varies' is allowed only on cohort events.",
                            event_id=event_id,
                        )
        for flag_name in spec.CONDITION_BOOL_FIELDS:
            if flag_name in cond:
                self._check_true_flag(cond[flag_name], f"{path}.{flag_name}", event_id=event_id)

        if cond.get("antitrust") is True and cond.get("regulatory") != "concern":
            self.err(
                "domain.antitrust_requires_concern",
                f"{path}.antitrust",
                f"conditions.antitrust == true requires conditions.regulatory == 'concern'; found {cond.get('regulatory')!r}.",
                event_id=event_id,
            )
        if cond.get("diligence_2wk_plus") is True and _str_or_none(cond.get("due_diligence")) in {"complete", "confirmatory"}:
            self.err(
                "domain.diligence_2wk_conflict",
                f"{path}.diligence_2wk_plus",
                f"conditions.diligence_2wk_plus == true forbids due_diligence == {cond.get('due_diligence')!r}.",
                event_id=event_id,
            )
        if cond.get("cohort_conditions_vary") is True and not is_cohort:
            self.err(
                "domain.cohort_only",
                f"{path}.cohort_conditions_vary",
                "conditions.cohort_conditions_vary is allowed only on cohort events.",
                event_id=event_id,
            )
        if cond.get("docs_only_remaining") is True and (
            cond.get("due_diligence") == "not_begun" or cond.get("diligence_2wk_plus") is True
        ):
            self.warn(
                "conditions.docs_only_conflict",
                f"{path}.docs_only_remaining",
                "docs_only_remaining is set alongside not_begun or diligence_2wk_plus; verify condition primitives.",
                event_id=event_id,
            )

    def _check_event_dates(
        self,
        ev: dict[str, Any],
        path: str,
        *,
        event_id: str | None,
        event_type: str | None,
        previous_sort: dt.date | None,
        filing_date: dt.date | None,
    ) -> dt.date | None:
        has_date = "date" in ev
        has_when = "when" in ev
        has_sort = "sort_date" in ev
        has_from = "date_from" in ev
        has_to = "date_to" in ev
        raised = False
        if "sort_date_raised" in ev:
            raised = self._check_true_flag(ev["sort_date_raised"], f"{path}.sort_date_raised", event_id=event_id)

        eff_sort: dt.date | None = None

        if has_date:
            exact = self._check_iso_date(ev["date"], f"{path}.date", event_id=event_id)
            for conflict in ("when", "date_from", "date_to"):
                if conflict in ev:
                    self.err(
                        "date.shorthand_conflict",
                        f"{path}.{conflict}",
                        f"Exact-date shorthand 'date' forbids '{conflict}'.",
                        event_id=event_id,
                    )
            if raised:
                if not has_sort:
                    self.err("date.sort_date_required", f"{path}.sort_date", "sort_date is required when sort_date_raised is true.", event_id=event_id)
                else:
                    eff_sort = self._check_iso_date(ev["sort_date"], f"{path}.sort_date", event_id=event_id)
                    if exact and eff_sort:
                        if eff_sort <= exact:
                            self.err("date.sort_date_not_raised", f"{path}.sort_date", f"sort_date ({eff_sort}) must exceed date ({exact}) when sort_date_raised is true.", event_id=event_id)
                        elif previous_sort is None or eff_sort != previous_sort:
                            self.err(
                                "date.sort_date_raised_invalid",
                                f"{path}.sort_date",
                                f"sort_date_raised requires sort_date ({eff_sort}) to equal the prior event's sort_date ({previous_sort}).",
                                event_id=event_id,
                            )
            else:
                if has_sort:
                    self.err(
                        "date.redundant_sort_date",
                        f"{path}.sort_date",
                        "Omit sort_date when exact 'date' is used and sort_date_raised is not set.",
                        event_id=event_id,
                    )
                eff_sort = exact
        else:
            if not has_when:
                self.err("date.missing_date_or_when", path, "Event must have either exact 'date' or 'when' + 'sort_date'.", event_id=event_id)
            else:
                if self._check_nonempty_str(ev["when"], f"{path}.when", label="when", event_id=event_id):
                    if spec.EXACT_WHEN_DAY_RE.fullmatch(ev["when"].strip()):
                        self.err(
                            "date.use_exact_shorthand",
                            f"{path}.when",
                            f"Exact single-day expression {ev['when']!r} must use exact-date shorthand 'date': 'YYYY-MM-DD'.",
                            event_id=event_id,
                        )
            if not has_sort:
                self.err("date.sort_date_required", f"{path}.sort_date", "sort_date is required when 'date' is omitted.", event_id=event_id)
            else:
                eff_sort = self._check_iso_date(ev["sort_date"], f"{path}.sort_date", event_id=event_id)

            date_from = self._check_iso_date(ev["date_from"], f"{path}.date_from", event_id=event_id) if has_from else None
            date_to = self._check_iso_date(ev["date_to"], f"{path}.date_to", event_id=event_id) if has_to else None

            if date_from and date_to:
                if date_from > date_to:
                    self.err("date.window_reversed", f"{path}.date_from", f"date_from ({date_from}) is later than date_to ({date_to}).", event_id=event_id)
                elif date_from == date_to:
                    self.err(
                        "date.use_exact_shorthand",
                        path,
                        f"Single-day window ({date_from}..{date_to}) must use exact-date shorthand 'date': {date_from.isoformat()!r}.",
                        event_id=event_id,
                    )

            if eff_sort and date_from and eff_sort < date_from:
                self.err("date.sort_outside_window", f"{path}.sort_date", f"sort_date ({eff_sort}) falls before date_from ({date_from}).", event_id=event_id)

            if raised:
                if not date_to:
                    self.err("date.sort_date_not_raised", f"{path}.sort_date_raised", "sort_date_raised requires date or date_to that sort_date exceeds.", event_id=event_id)
                elif eff_sort and eff_sort <= date_to:
                    self.err("date.sort_date_not_raised", f"{path}.sort_date", f"sort_date ({eff_sort}) must exceed date_to ({date_to}) when sort_date_raised is true.", event_id=event_id)
                elif eff_sort and (previous_sort is None or eff_sort != previous_sort):
                    self.err(
                        "date.sort_date_raised_invalid",
                        f"{path}.sort_date",
                        f"sort_date_raised requires sort_date ({eff_sort}) to equal the prior event's sort_date ({previous_sort}).",
                        event_id=event_id,
                    )
            elif eff_sort and date_to and eff_sort > date_to:
                self.err(
                    "date.sort_outside_window",
                    f"{path}.sort_date",
                    f"sort_date ({eff_sort}) falls after date_to ({date_to}); set sort_date_raised: true only when order requires matching prior sort_date.",
                    event_id=event_id,
                )

        if eff_sort is not None:
            if previous_sort is not None and eff_sort < previous_sort:
                self.err(
                    "date.sort_decreases",
                    f"{path}.sort_date" if has_sort else f"{path}.date",
                    f"Effective sort_date ({eff_sort}) is earlier than prior event's sort_date ({previous_sort}).",
                    event_id=event_id,
                )
            if filing_date is not None and eff_sort > filing_date:
                if event_type in spec.ANNOUNCING_EVENT_TYPES and _is_nonempty_str(ev.get("note")):
                    self.warn(
                        "date.after_filing_date_future",
                        f"{path}.sort_date" if has_sort else f"{path}.date",
                        f"Announcing event sort_date ({eff_sort}) exceeds filing_date ({filing_date}); normally record future scheduled date in note/due_date while dating event on announcement date.",
                        event_id=event_id,
                    )
                else:
                    self.err(
                        "date.after_filing_date",
                        f"{path}.sort_date" if has_sort else f"{path}.date",
                        f"Effective sort_date ({eff_sort}) exceeds deal.filing_date ({filing_date}).",
                        event_id=event_id,
                    )

        return eff_sort

    # ---- Step 3: Events & cross-table validation ----
    def _check_events(
        self,
        events: Any,
        *,
        process_by_id: dict[str, dict[str, Any]],
        round_by_id: dict[str, dict[str, Any]],
        party_by_id: dict[str, dict[str, Any]],
        filing_date: dt.date | None,
    ) -> dict[str, Any]:
        if not isinstance(events, list):
            self.err("schema.type", "events", f"Expected array for 'events'; got {type(events).__name__}.")
            return {}

        event_by_id: dict[str, dict[str, Any]] = {}
        event_index: dict[str, int] = {}
        resolved_terms: dict[str, dict[str, Any]] = {}
        group_ancestors: dict[tuple[str, str], set[str]] = defaultdict(set)
        group_parents: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
        group_leaves: dict[tuple[str, str], list[int]] = defaultdict(list)
        party_resets: dict[tuple[str, str], list[tuple[int, str, str]]] = defaultdict(list)
        latest_priced_bid: dict[tuple[str, str], tuple[str, Any]] = {}

        used_processes: set[str] = set()
        round_events: dict[str, list[tuple[int, str, str]]] = defaultdict(list)  # rid -> [(idx, eid, etype)]
        round1_opened_procs: set[str] = set()
        signing_events: list[tuple[int, dict[str, Any]]] = []
        announced_events: list[int] = []
        whole_company_bid_count = 0
        inferred_round_openings = False

        # Tracking for semantic warnings & high-signal lints
        party_events: dict[str, set[str]] = defaultdict(set)
        party_pivoted: set[str] = set()
        bid_excl_requests: dict[tuple[str, str, dt.date], str] = {}
        excl_req_events: list[tuple[str, str, str, dt.date, str]] = []
        alt_refs: list[tuple[str, str, dict[str, Any]]] = []  # (path, eid, ev)
        proc_restart_event: dict[str, tuple[dt.date, str]] = {}
        proc_first_date: dict[str, tuple[dt.date, str]] = {}
        proc_live_parties: dict[str, set[str]] = defaultdict(set)
        proc_cohort_exact_rem: dict[tuple[str, str], int] = {}
        proc_has_bidder_ev: set[str] = set()
        proc_last_date: dict[str, dt.date] = {}
        proc_signed: set[str] = set()
        final_triggers: list[tuple[str, str, str, str]] = []  # (path, proc_id, eid, label)
        proc_last_excl_grantee: dict[str, str] = {}
        round_excl_ended: dict[tuple[str, str], str | None] = {}
        round_last_date: dict[tuple[str, str], dt.date] = {}
        proc_last_date_any: dict[str, dt.date] = {}

        previous_sort: dt.date | None = None

        def _has_unbroken_spell(
            proc_key: str,
            src_pid: str,
            src_idx: int,
            dst_pid: str,
            dst_idx: int,
        ) -> bool:
            """Return True iff participation flows unbroken from (src_pid, src_idx) to (dst_pid, dst_idx)."""
            memo: dict[tuple[str, int], bool] = {}

            def _reach(unit: str, end_i: int) -> bool:
                state = (unit, end_i)
                if state in memo:
                    return memo[state]
                memo[state] = False
                resets = party_resets.get((proc_key, unit), ())
                leaves = group_leaves.get((proc_key, unit), ())
                if (
                    unit == src_pid
                    and not any(src_idx < r_i < end_i for r_i, _, _ in resets)
                    and not any(src_idx < l_i < end_i for l_i in leaves)
                ):
                    memo[state] = True
                    return True
                for gc_i, parent_pid in group_parents.get((proc_key, unit), ()):
                    if src_idx < gc_i < end_i:
                        if (
                            not any(gc_i < r_i < end_i for r_i, _, _ in resets)
                            and not any(gc_i < l_i < end_i for l_i in leaves)
                            and _reach(parent_pid, gc_i)
                        ):
                            memo[state] = True
                            return True
                return False

            return _reach(dst_pid, dst_idx)

        for idx, ev in enumerate(events):
            path = f"events[{idx}]"
            if not isinstance(ev, dict):
                self.err("schema.type", path, f"Expected object; got {type(ev).__name__}.")
                continue

            eid = ev.get("id") if isinstance(ev.get("id"), str) and ev.get("id").strip() else None

            # Unknown top-level event fields
            for key in sorted(set(ev) - spec.EVENT_ALL_FIELDS):
                self.err("schema.additional_property", f"{path}.{key}", f"Unknown event property {key!r}.", event_id=eid)
            for req in sorted(spec.EVENT_CORE_REQUIRED_FIELDS - set(ev)):
                self.err("schema.required", f"{path}.{req}", f"Required event property {req!r} is missing.", event_id=eid)

            if "id" in ev and self._check_nonempty_str(ev["id"], f"{path}.id", pattern=spec.EVENT_ID_RE, label="event id", event_id=eid):
                if ev["id"] in event_by_id:
                    self.err("id.duplicate", f"{path}.id", f"Duplicate event id {ev['id']!r}.", event_id=eid)
                else:
                    event_by_id[ev["id"]] = ev
                    event_index[ev["id"]] = idx

            # process_id
            proc_id = ev.get("process_id")
            valid_proc = False
            if "process_id" in ev and self._check_nonempty_str(proc_id, f"{path}.process_id", pattern=spec.PROCESS_ID_RE, label="process_id", event_id=eid):
                if proc_id not in process_by_id:
                    self.err("fk.process_id", f"{path}.process_id", f"Unknown process_id {proc_id!r}.", event_id=eid)
                else:
                    valid_proc = True
                    used_processes.add(proc_id)

            # event_type & payload allowlist gating
            etype = ev.get("event_type")
            valid_etype = "event_type" in ev and self._check_enum(etype, spec.EVENT_TYPES, f"{path}.event_type", label="event_type", event_id=eid)
            if valid_etype:
                allowed_payloads = spec.EVENT_PAYLOAD_FIELDS_BY_TYPE[etype]
                for key in sorted((set(ev) & spec.EVENT_ALL_PAYLOAD_FIELDS) - allowed_payloads):
                    self.err(
                        "event.payload_forbidden_for_type",
                        f"{path}.{key}",
                        f"Property {key!r} is not allowed on event_type {etype!r}.",
                        event_id=eid,
                    )

            # round_id vs stage
            has_round = "round_id" in ev
            has_stage = "stage" in ev
            if has_round == has_stage:
                self.err(
                    "event.round_or_stage",
                    path,
                    "Event must specify exactly one of 'round_id' or 'stage'.",
                    event_id=eid,
                )
            rid = ev.get("round_id") if has_round else None
            if has_round and self._check_nonempty_str(rid, f"{path}.round_id", pattern=spec.ROUND_ID_RE, label="round_id", event_id=eid):
                rnd = round_by_id.get(rid)
                if rnd is None:
                    self.err("fk.round_id", f"{path}.round_id", f"Unknown round_id {rid!r}.", event_id=eid)
                else:
                    if valid_proc and rnd.get("process_id") != proc_id:
                        self.err(
                            "fk.round_process_mismatch",
                            f"{path}.round_id",
                            f"Round {rid!r} belongs to process {rnd.get('process_id')!r}, not {proc_id!r}.",
                            event_id=eid,
                        )
                    round_events[rid].append((idx, eid or f"#{idx + 1}", etype or ""))
                    if etype == "round_opened" and rnd.get("round_num") == 1 and valid_proc:
                        round1_opened_procs.add(proc_id)
            if has_stage:
                if self._check_enum(ev["stage"], spec.EVENT_STAGES, f"{path}.stage", label="stage", event_id=eid):
                    if etype == "round_opened":
                        self.err("round.opening_needs_round_id", f"{path}.stage", "round_opened must reference a numbered round_id, not stage.", event_id=eid)
                    elif ev["stage"] == "pre" and valid_proc and proc_id in round1_opened_procs and etype not in spec.EXIT_EVENT_TYPES:
                        self.err(
                            "round.pre_after_opening",
                            f"{path}.stage",
                            f"stage 'pre' is allowed only before round 1 of process {proc_id!r} opens (except exits).",
                            event_id=eid,
                        )

            # party_id & actor role validation
            party_id = ev.get("party_id")
            party: dict[str, Any] | None = None
            role: str | None = None
            is_target = party_id == spec.TARGET_PARTY_ID
            if "party_id" in ev and self._check_nonempty_str(party_id, f"{path}.party_id", pattern=spec.EVENT_PARTY_ID_RE, label="party_id", event_id=eid):
                if not is_target:
                    party = party_by_id.get(party_id)
                    if party is None:
                        self.err("fk.party_id", f"{path}.party_id", f"Unknown party_id {party_id!r}.", event_id=eid)
                    else:
                        role = _str_or_none(party.get("role"))
                        if valid_etype:
                            party_events[party_id].add(etype)
                            if etype == "withdrew" and ev.get("scope_pivot_partial") is True:
                                party_pivoted.add(party_id)
                            if party.get("scope_only_partial") is True and etype != "other_scope_bid":
                                self.err(
                                    "domain.scope_only_partial",
                                    f"{path}.party_id",
                                    f"scope_only_partial party {party_id!r} may appear ONLY on other_scope_bid (found {etype!r}).",
                                    event_id=eid,
                                )

            is_cohort = role == "cohort"
            is_bidder = role == "bidder"

            if valid_etype and (is_target or party is not None):
                if etype in (
                    spec.BID_EVENT_TYPES
                    | spec.EXIT_EVENT_TYPES
                    | frozenset({"nda_signed", "stage_admission", "re_entered", "bidding_group_changed"})
                ):
                    if role not in spec.BIDDER_ROLES:
                        self.err(
                            "event.party_role",
                            f"{path}.party_id",
                            f"event_type {etype!r} requires a bidder or cohort party_id; got {party_id!r} (role={role or 'target'!r}).",
                            event_id=eid,
                        )
                elif etype == "merger_agreement_signed":
                    if role != "bidder":
                        self.err(
                            "event.party_role",
                            f"{path}.party_id",
                            f"merger_agreement_signed requires a single 'bidder' party_id (never 'target'); got {party_id!r}.",
                            event_id=eid,
                        )
                elif etype == "activist":
                    if role != "activist":
                        self.err("event.party_role", f"{path}.party_id", f"activist event requires role 'activist'; got {party_id!r}.", event_id=eid)
                elif etype in {"adviser_engaged", "adviser_ended"}:
                    if role not in spec.ADVISER_ROLES:
                        self.err("event.party_role", f"{path}.party_id", f"{etype!r} requires an adviser party_id; got {party_id!r}.", event_id=eid)
                elif etype == "target_sale_decision":
                    if not is_target:
                        self.err("event.party_role", f"{path}.party_id", f"target_sale_decision requires party_id 'target'; got {party_id!r}.", event_id=eid)
                elif etype in {
                    "round_opened",
                    "deadline_set",
                    "deadline_revised",
                    "deadline",
                    "process_terminated",
                    "process_restarted",
                    "sale_process_announced",
                } and not is_target:
                    self.warn(
                        "event.expected_target_actor",
                        f"{path}.party_id",
                        f"{etype!r} normally uses party_id 'target'; found {party_id!r}.",
                        event_id=eid,
                    )

            # inferred
            is_inferred = False
            if "inferred" in ev:
                is_inferred = self._check_true_flag(ev["inferred"], f"{path}.inferred", event_id=eid)
                if valid_etype and etype not in spec.INFERRED_EVENT_TYPES:
                    self.err(
                        "domain.inferred_event_type",
                        f"{path}.inferred",
                        f"inferred: true is allowed only on exits, round_opened, and process_restarted; found {etype!r}.",
                        event_id=eid,
                    )
                if valid_etype and etype == "round_opened":
                    inferred_round_openings = True

            # Dates & chronology
            eff_sort = self._check_event_dates(
                ev,
                path,
                event_id=eid,
                event_type=etype if valid_etype else None,
                previous_sort=previous_sort,
                filing_date=filing_date,
            )
            if eff_sort is not None:
                previous_sort = eff_sort

            # Quote, page, also_pages, note
            if "quote" in ev:
                self.quotes_total += 1
                if self._check_nonempty_str(ev["quote"], f"{path}.quote", label="quote", event_id=eid):
                    wc = _word_count(ev["quote"])
                    if wc < spec.QUOTE_MIN_WORDS or wc > spec.QUOTE_MAX_WORDS:
                        self.err(
                            "quote.length",
                            f"{path}.quote",
                            f"Quote has {wc} word(s); must be {spec.QUOTE_MIN_WORDS}..{spec.QUOTE_MAX_WORDS} words.",
                            event_id=eid,
                        )
                    if self.filing_texts is not None:
                        if quote_in_filing(ev["quote"], self.filing_texts):
                            self.quotes_matched += 1
                        else:
                            self.quotes_unmatched += 1
                            self.err(
                                "quote.not_contiguous_in_filing",
                                f"{path}.quote",
                                "Normalized quote does not appear as one contiguous verbatim substring in the parsed filing HTML.",
                                event_id=eid,
                            )
                elif self.filing_texts is not None:
                    self.quotes_unmatched += 1

            if "page" in ev:
                self._check_nonempty_str(ev["page"], f"{path}.page", label="page", event_id=eid)
            if "also_pages" in ev:
                self._check_str_list(ev["also_pages"], f"{path}.also_pages", label="page", event_id=eid)
            if "note" in ev and self._check_nonempty_str(ev["note"], f"{path}.note", label="note", event_id=eid):
                nwc = _word_count(ev["note"])
                if nwc > spec.NOTE_ERROR_WORDS:
                    self.err(
                        "note.length_hard_limit",
                        f"{path}.note",
                        f"Note has {nwc} words (hard limit {spec.NOTE_ERROR_WORDS}; target <= {spec.NOTE_WARN_WORDS}).",
                        event_id=eid,
                    )
                elif nwc > spec.NOTE_WARN_WORDS:
                    self.warn(
                        "note.length_advisory",
                        f"{path}.note",
                        f"Note has {nwc} words; target is <= {spec.NOTE_WARN_WORDS} factual words.",
                        event_id=eid,
                    )

            # Payload 1: count & single-bidder cohort links
            if "count" in ev:
                if not is_cohort:
                    self.err(
                        "count.non_cohort",
                        f"{path}.count",
                        f"count is allowed ONLY on role=='cohort' events (single bidders default to 1); found role={role or 'target'!r}.",
                        event_id=eid,
                    )
                else:
                    self._check_count(
                        ev["count"],
                        f"{path}.count",
                        event_type=etype or "",
                        event_party_id=party_id if isinstance(party_id, str) else None,
                        party_by_id=party_by_id,
                        event_id=eid,
                    )
            elif is_cohort and valid_etype and etype in spec.COUNT_REQUIRED_FOR_COHORT_EVENT_TYPES:
                self.err(
                    "count.required_for_cohort",
                    f"{path}.count",
                    f"count is required on cohort {etype!r} events.",
                    event_id=eid,
                )

            if "from_cohort_id" in ev or "outside_cohorts" in ev:
                if not is_bidder:
                    self.err(
                        "count.cohort_link_role",
                        f"{path}.from_cohort_id" if "from_cohort_id" in ev else f"{path}.outside_cohorts",
                        f"from_cohort_id/outside_cohorts is allowed only on single-bidder (role=='bidder') events; got role={role or 'target'!r}.",
                        event_id=eid,
                    )
                if "from_cohort_id" in ev and "outside_cohorts" in ev:
                    self.err("count.cohort_link_conflict", path, "from_cohort_id and outside_cohorts are mutually exclusive.", event_id=eid)
                if "outside_cohorts" in ev:
                    self._check_true_flag(ev["outside_cohorts"], f"{path}.outside_cohorts", event_id=eid)
                if "from_cohort_id" in ev and self._check_nonempty_str(ev["from_cohort_id"], f"{path}.from_cohort_id", pattern=spec.PARTY_ID_RE, label="from_cohort_id", event_id=eid):
                    fc = party_by_id.get(ev["from_cohort_id"])
                    if fc is None:
                        self.err("fk.from_cohort_id", f"{path}.from_cohort_id", f"Unknown cohort party_id {ev['from_cohort_id']!r}.", event_id=eid)
                    elif fc.get("role") != "cohort":
                        self.err("fk.from_cohort_role", f"{path}.from_cohort_id", f"from_cohort_id {ev['from_cohort_id']!r} must have role 'cohort'; got {fc.get('role')!r}.", event_id=eid)
                    elif fc.get("scope_only_partial") is True:
                        self.err("domain.scope_only_partial", f"{path}.from_cohort_id", f"scope_only_partial cohort {ev['from_cohort_id']!r} cannot be referenced in from_cohort_id.", event_id=eid)

            if "from_cohort_ids" in ev:
                if not is_cohort:
                    self.err(
                        "count.aggregate_cohort_link_role",
                        f"{path}.from_cohort_ids",
                        f"from_cohort_ids is allowed only on cohort (role=='cohort') events; got role={role or 'target'!r}.",
                        event_id=eid,
                    )
                if "from_cohort_id" in ev or "outside_cohorts" in ev:
                    self.err(
                        "count.cohort_link_conflict",
                        f"{path}.from_cohort_ids",
                        "from_cohort_ids is mutually exclusive with from_cohort_id and outside_cohorts.",
                        event_id=eid,
                    )
                parent_ids = self._check_party_fk_list(
                    ev["from_cohort_ids"],
                    f"{path}.from_cohort_ids",
                    party_by_id,
                    allowed_roles=frozenset({"cohort"}),
                    forbid_partial=True,
                    event_id=eid,
                )
                if isinstance(party_id, str) and party_id in parent_ids:
                    self.err(
                        "count.self_reference",
                        f"{path}.from_cohort_ids",
                        f"from_cohort_ids cannot reference the event's own party_id {party_id!r}.",
                        event_id=eid,
                    )

            # Payload 2: stage invitation list (round_opened only)
            if valid_etype and etype == "round_opened":
                invited: list[str] = []
                excluded: list[str] = []
                if "invited_party_ids" in ev:
                    invited = self._check_party_fk_list(
                        ev["invited_party_ids"], f"{path}.invited_party_ids", party_by_id, allowed_roles=spec.BIDDER_ROLES, event_id=eid
                    )
                if "explicit_exclusion_ids" in ev:
                    excluded = self._check_party_fk_list(
                        ev["explicit_exclusion_ids"], f"{path}.explicit_exclusion_ids", party_by_id, allowed_roles=spec.BIDDER_ROLES, event_id=eid
                    )
                overlap = sorted(set(invited) & set(excluded))
                if overlap:
                    self.err("stage.invite_exclude_overlap", path, f"Party ID(s) in both invited_party_ids and explicit_exclusion_ids: {overlap}.", event_id=eid)

            # Payload 3: Bids
            if valid_etype and etype in spec.BID_EVENT_TYPES:
                if etype in spec.WHOLE_BID_EVENT_TYPES:
                    whole_company_bid_count += 1

                if "alternative_to" in ev:
                    if self._check_nonempty_str(ev["alternative_to"], f"{path}.alternative_to", pattern=spec.EVENT_ID_RE, label="alternative_to", event_id=eid):
                        alt_refs.append((path, eid or f"#{idx + 1}", ev))

                # Commitment cues
                for cue in spec.BID_COMMITMENT_CUE_FIELDS:
                    if cue in ev:
                        self._check_true_flag(ev[cue], f"{path}.{cue}", event_id=eid)
                if ev.get("mixed_cohort_formality") is True and not is_cohort:
                    self.err("domain.cohort_only", f"{path}.mixed_cohort_formality", "mixed_cohort_formality is allowed only on cohort events.", event_id=eid)
                if ev.get("has_agreement_markup") is True and ev.get("markup_withdrawn") is True:
                    self.warn("bid.markup_cue_conflict", path, "Both has_agreement_markup and markup_withdrawn are true on the same bid.", event_id=eid)

                # Conditions (required on all bid types)
                if "conditions" not in ev:
                    self.err("schema.required", f"{path}.conditions", f"conditions object is required on {etype!r} events.", event_id=eid)
                else:
                    self._check_conditions(ev["conditions"], f"{path}.conditions", is_cohort=is_cohort, event_id=eid)
                    if (
                        valid_proc
                        and isinstance(party_id, str)
                        and eff_sort is not None
                        and isinstance(ev["conditions"], dict)
                        and _str_or_none(ev["conditions"].get("exclusivity")) in {"requested", "required"}
                    ):
                        bid_excl_requests.setdefault((proc_id, party_id, eff_sort), eid or f"#{idx + 1}")

                if "upfront" in ev:
                    self._check_upfront(ev["upfront"], f"{path}.upfront", event_id=eid)
                if "unpriced_basis" in ev:
                    self._check_enum(ev["unpriced_basis"], spec.UNPRICED_BASES, f"{path}.unpriced_basis", label="unpriced_basis", event_id=eid)
                if "upfront" in ev and "unpriced_basis" in ev:
                    self.err("bid.upfront_and_unpriced", path, "upfront and unpriced_basis are mutually exclusive.", event_id=eid)
                if "stock" in ev:
                    self._check_stock(ev["stock"], f"{path}.stock", is_cohort=is_cohort, event_id=eid)
                if "cvr" in ev:
                    self._check_cvr(ev["cvr"], f"{path}.cvr", is_cohort=is_cohort, event_type=etype, event_id=eid)

                if etype == "other_scope_bid":
                    if "other_scope" not in ev:
                        self.err("schema.required", f"{path}.other_scope", "other_scope is required on other_scope_bid.", event_id=eid)
                    else:
                        self._check_other_scope(ev["other_scope"], f"{path}.other_scope", event_id=eid)
                    if "stock" not in ev:
                        self.err("schema.required", f"{path}.stock", "stock is required on other_scope_bid.", event_id=eid)
                else:
                    # Whole-company bid or bid_reaffirmed
                    same_ref = ev.get("same_offer_as")
                    if etype == "bid_reaffirmed" and "same_offer_as" not in ev:
                        self.err("bid.reaffirmed_same_offer_required", f"{path}.same_offer_as", "same_offer_as is required on bid_reaffirmed.", event_id=eid)

                    if "same_offer_as" in ev:
                        if self._check_nonempty_str(same_ref, f"{path}.same_offer_as", pattern=spec.EVENT_ID_RE, label="same_offer_as", event_id=eid):
                            target_ev = event_by_id.get(same_ref)
                            if target_ev is None or event_index.get(same_ref, idx) >= idx:
                                self.err(
                                    "fk.same_offer_as",
                                    f"{path}.same_offer_as",
                                    f"same_offer_as {same_ref!r} must point to an earlier event in events[].",
                                    event_id=eid,
                                )
                            elif _str_or_none(target_ev.get("event_type")) not in spec.WHOLE_BID_EVENT_TYPES:
                                self.err(
                                    "fk.same_offer_as_type",
                                    f"{path}.same_offer_as",
                                    f"same_offer_as {same_ref!r} points to {target_ev.get('event_type')!r}, not a whole-company bid.",
                                    event_id=eid,
                                )
                            elif valid_proc and target_ev.get("process_id") != proc_id:
                                self.err(
                                    "fk.same_offer_as_process",
                                    f"{path}.same_offer_as",
                                    f"same_offer_as {same_ref!r} is in process {target_ev.get('process_id')!r}, not {proc_id!r}.",
                                    event_id=eid,
                                )
                            else:
                                target_pid = _str_or_none(target_ev.get("party_id"))
                                ancestors = group_ancestors.get((proc_id, party_id), set()) if valid_proc and isinstance(party_id, str) else set()
                                if target_pid != party_id and target_pid not in ancestors:
                                    self.err(
                                        "fk.same_offer_as_party",
                                        f"{path}.same_offer_as",
                                        f"same_offer_as {same_ref!r} belongs to party {target_pid!r}, which is neither {party_id!r} nor an ancestor unit.",
                                        event_id=eid,
                                    )
                                else:
                                    target_idx = event_index[same_ref]
                                    across_reentry = False
                                    if valid_proc and isinstance(party_id, str) and isinstance(target_pid, str):
                                        lineage_units = {party_id, target_pid} | ancestors
                                        intervening_resets: list[tuple[int, str, str, str]] = [
                                            (r_i, r_eid, r_et, u)
                                            for u in lineage_units
                                            for r_i, r_eid, r_et in party_resets.get((proc_id, u), ())
                                            if target_idx < r_i < idx
                                        ]
                                        if intervening_resets and not _has_unbroken_spell(
                                            proc_id, target_pid, target_idx, party_id, idx
                                        ):
                                            across_reentry = True
                                            preferred = (
                                                [item for item in intervening_resets if item[3] == party_id]
                                                or [item for item in intervening_resets if item[3] == target_pid]
                                                or intervening_resets
                                            )
                                            _, r_eid, r_et, _ = max(preferred, key=lambda item: item[0])
                                            self.err(
                                                "bid.same_offer_across_reentry",
                                                f"{path}.same_offer_as",
                                                f"same_offer_as {same_ref!r} crosses an intervening exit or re-entry "
                                                f"({r_et} {r_eid!r}) in process {proc_id!r}; a post-re-entry bid "
                                                "starts a fresh participation spell and must omit same_offer_as "
                                                "(use event_type 'bid' and record explicit 'upfront' or 'unpriced_basis', "
                                                "'stock', and any 'cvr').",
                                                event_id=eid,
                                            )

                                    if same_ref in resolved_terms:
                                        # Compare any explicitly repeated terms against target's resolved terms
                                        base = resolved_terms[same_ref]
                                        for term_field in ("upfront", "unpriced_basis", "stock", "cvr"):
                                            if term_field in ev:
                                                if not _terms_equal(ev[term_field], base.get(term_field)):
                                                    self.err(
                                                        "bid.same_offer_mismatch",
                                                        f"{path}.{term_field}",
                                                        f"Repeated '{term_field}' on same_offer_as={same_ref!r} does not equal target offer's '{term_field}'.",
                                                        event_id=eid,
                                                    )
                                        # Record resolved terms for downstream chained same_offer_as
                                        if eid:
                                            resolved_terms[eid] = dict(base)
                                        # Semantic check: intervening different price by same unit
                                        if not across_reentry and valid_proc and isinstance(party_id, str):
                                            latest = latest_priced_bid.get((proc_id, party_id))
                                            base_price_sig = (_canonical_value(base.get("upfront")), _canonical_value(base.get("cvr")))
                                            if latest is not None and latest[0] != same_ref and latest[1] != base_price_sig:
                                                self.warn(
                                                    "bid.same_offer_after_revision",
                                                    f"{path}.same_offer_as",
                                                    f"same_offer_as {same_ref!r} follows intervening differently priced bid {latest[0]!r}; returning to an older price is a revision (omit same_offer_as).",
                                                    event_id=eid,
                                                )
                    else:
                        # Independent whole-company bid
                        if "upfront" not in ev and "unpriced_basis" not in ev:
                            self.err(
                                "bid.price_or_unpriced_required",
                                path,
                                "Whole-company bid without same_offer_as requires either 'upfront' or 'unpriced_basis'.",
                                event_id=eid,
                            )
                        if "stock" not in ev:
                            self.err(
                                "schema.required",
                                f"{path}.stock",
                                "Whole-company bid without same_offer_as requires 'stock'.",
                                event_id=eid,
                            )
                        if eid:
                            resolved_terms[eid] = {
                                "upfront": ev.get("upfront"),
                                "unpriced_basis": ev.get("unpriced_basis"),
                                "stock": ev.get("stock"),
                                "cvr": ev.get("cvr"),
                            }
                        if valid_proc and isinstance(party_id, str) and "upfront" in ev:
                            latest_priced_bid[(proc_id, party_id)] = (
                                eid or f"#{idx + 1}",
                                (_canonical_value(ev.get("upfront")), _canonical_value(ev.get("cvr"))),
                            )

            # Payload 4: Deadlines, exits, and other payloads
            if valid_etype and etype == "nda_signed":
                if "reused_nda" in ev:
                    self._check_true_flag(ev["reused_nda"], f"{path}.reused_nda", event_id=eid)

            elif valid_etype and etype == "round_opened":
                if "sets_due_date" in ev and "sets_due_date_text" in ev:
                    self.err("deadline.date_and_text_conflict", path, "sets_due_date and sets_due_date_text are mutually exclusive.", event_id=eid)
                if "sets_due_date" in ev:
                    self._check_iso_date(ev["sets_due_date"], f"{path}.sets_due_date", event_id=eid)
                if "sets_due_date_text" in ev:
                    self._check_nonempty_str(ev["sets_due_date_text"], f"{path}.sets_due_date_text", label="sets_due_date_text", event_id=eid)
                if "due_date_status" in ev:
                    self._check_enum(ev["due_date_status"], spec.DUE_DATE_STATUSES, f"{path}.due_date_status", label="due_date_status", event_id=eid)
                    if "sets_due_date" not in ev and "sets_due_date_text" not in ev:
                        self.err(
                            "deadline.status_without_due_date",
                            f"{path}.due_date_status",
                            "due_date_status on round_opened requires sets_due_date or sets_due_date_text.",
                            event_id=eid,
                        )

            elif valid_etype and etype in {"deadline_set", "deadline_revised"}:
                has_dd = "due_date" in ev
                has_ddt = "due_date_text" in ev
                if has_dd == has_ddt:
                    self.err(
                        "deadline.due_date_required",
                        path,
                        f"{etype!r} requires exactly one of 'due_date' or 'due_date_text'.",
                        event_id=eid,
                    )
                if has_dd:
                    self._check_iso_date(ev["due_date"], f"{path}.due_date", event_id=eid)
                if has_ddt:
                    self._check_nonempty_str(ev["due_date_text"], f"{path}.due_date_text", label="due_date_text", event_id=eid)
                if "prior_due_date" in ev:
                    self._check_iso_date(ev["prior_due_date"], f"{path}.prior_due_date", event_id=eid)
                if "due_date_status" in ev:
                    self._check_enum(ev["due_date_status"], spec.DUE_DATE_STATUSES, f"{path}.due_date_status", label="due_date_status", event_id=eid)

            elif valid_etype and etype == "deadline":
                if "deadline_outcome" not in ev:
                    self.err("schema.required", f"{path}.deadline_outcome", "deadline_outcome is required on 'deadline' events.", event_id=eid)
                else:
                    self._check_enum(ev["deadline_outcome"], spec.DEADLINE_OUTCOMES, f"{path}.deadline_outcome", label="deadline_outcome", event_id=eid)
                if "last_late_bid_date" in ev:
                    late_d = self._check_iso_date(ev["last_late_bid_date"], f"{path}.last_late_bid_date", event_id=eid)
                    if ev.get("deadline_outcome") != "extended_late_bid":
                        self.err(
                            "deadline.late_bid_date_forbidden",
                            f"{path}.last_late_bid_date",
                            "last_late_bid_date is allowed only when deadline_outcome == 'extended_late_bid'.",
                            event_id=eid,
                        )
                    elif late_d and eff_sort and late_d < eff_sort:
                        self.warn(
                            "deadline.late_bid_before_deadline",
                            f"{path}.last_late_bid_date",
                            f"last_late_bid_date ({late_d}) is earlier than deadline date ({eff_sort}).",
                            event_id=eid,
                        )
                if not has_round:
                    self.warn("deadline.outside_round", path, "Reached 'deadline' event has no round_id.", event_id=eid)

            elif valid_etype and etype in spec.EXIT_EVENT_TYPES:
                if "exit_reason" not in ev:
                    self.err("schema.required", f"{path}.exit_reason", f"exit_reason is required on {etype!r} events.", event_id=eid)
                else:
                    self._check_enum(ev["exit_reason"], spec.EXIT_REASONS, f"{path}.exit_reason", label="exit_reason", event_id=eid)
                if "inferred_basis" in ev:
                    if self._check_enum(ev["inferred_basis"], spec.INFERRED_BASES, f"{path}.inferred_basis", label="inferred_basis", event_id=eid):
                        if not is_inferred:
                            self.err(
                                "exit.inferred_basis_requires_inferred",
                                f"{path}.inferred_basis",
                                "inferred_basis requires inferred: true.",
                                event_id=eid,
                            )
                        expected_et = spec.INFERRED_BASIS_TO_EVENT_TYPE[ev["inferred_basis"]]
                        if etype != expected_et:
                            self.err(
                                "exit.inferred_basis_actor_mismatch",
                                f"{path}.inferred_basis",
                                f"inferred_basis {ev['inferred_basis']!r} maps to event_type {expected_et!r}, not {etype!r}.",
                                event_id=eid,
                            )
                        if ev["inferred_basis"] == "cohort_non_submitter" and not is_cohort:
                            self.err(
                                "domain.cohort_only",
                                f"{path}.inferred_basis",
                                "inferred_basis 'cohort_non_submitter' is allowed only on cohort events.",
                                event_id=eid,
                            )
                if "scope_pivot_partial" in ev:
                    self._check_true_flag(ev["scope_pivot_partial"], f"{path}.scope_pivot_partial", event_id=eid)
                if (
                    is_inferred
                    and etype in {"dropped_by_target", "did_not_submit", "not_selected_at_signing"}
                    and ev.get("exit_reason") == "not_stated"
                ):
                    self.err(
                        "exit.silent_auto_closure_boilerplate",
                        path,
                        f"Do not author silent inferred {etype!r} with exit_reason='not_stated'; "
                        "Layer 3 synthesizes P1-P5 silent exits automatically (keep explicit exits, "
                        "stated-reason dropped_by_target, and arithmetic-inferred withdrew).",
                        event_id=eid,
                    )

            elif valid_etype and etype == "bidding_group_changed":
                if "group_change" not in ev:
                    self.err("schema.required", f"{path}.group_change", "group_change is required on bidding_group_changed.", event_id=eid)
                elif not isinstance(ev["group_change"], dict):
                    self.err("schema.type", f"{path}.group_change", "group_change must be an object.", event_id=eid)
                else:
                    gc = ev["group_change"]
                    gc_path = f"{path}.group_change"
                    self._check_additional_and_required(gc, gc_path, spec.GROUP_CHANGE_FIELDS, spec.GROUP_CHANGE_FIELDS, event_id=eid)
                    action = gc.get("action")
                    if "action" in gc:
                        self._check_enum(action, spec.GROUP_CHANGE_ACTIONS, f"{gc_path}.action", label="group_change.action", event_id=eid)
                    from_ids = (
                        self._check_party_fk_list(
                            gc["from_party_ids"], f"{gc_path}.from_party_ids", party_by_id, allowed_roles=spec.BIDDER_ROLES, event_id=eid
                        )
                        if "from_party_ids" in gc
                        else []
                    )
                    to_ids = (
                        self._check_party_fk_list(
                            gc["to_party_ids"], f"{gc_path}.to_party_ids", party_by_id, allowed_roles=spec.BIDDER_ROLES, event_id=eid
                        )
                        if "to_party_ids" in gc
                        else []
                    )
                    if to_ids and party_id != to_ids[0]:
                        self.err(
                            "group_change.party_id_mismatch",
                            f"{path}.party_id",
                            f"On bidding_group_changed, event.party_id ({party_id!r}) must equal group_change.to_party_ids[0] ({to_ids[0]!r}).",
                            event_id=eid,
                        )
                    if action == "merge" and (len(from_ids) < 2 or len(to_ids) != 1):
                        self.warn("group_change.merge_arity", gc_path, "Merge normally combines >=2 from_party_ids into 1 to_party_id.", event_id=eid)
                    elif action == "split" and (len(from_ids) != 1 or len(to_ids) < 2):
                        self.warn("group_change.split_arity", gc_path, "Split normally divides 1 from_party_id into >=2 to_party_ids.", event_id=eid)
                    if valid_proc:
                        inherited: set[str] = set(from_ids)
                        for fid in from_ids:
                            inherited |= group_ancestors.get((proc_id, fid), set())
                        for tid in to_ids:
                            group_ancestors[(proc_id, tid)] |= inherited
                            for fid in from_ids:
                                group_parents[(proc_id, tid)].append((idx, fid))
                        for fid in from_ids:
                            if fid not in to_ids:
                                group_leaves[(proc_id, fid)].append(idx)

            elif valid_etype and etype == "activist":
                if "activist_stance" not in ev:
                    self.err("schema.required", f"{path}.activist_stance", "activist_stance is required on activist events.", event_id=eid)
                else:
                    self._check_enum(ev["activist_stance"], spec.ACTIVIST_STANCES, f"{path}.activist_stance", label="activist_stance", event_id=eid)

            elif valid_etype and etype == "exclusivity_changed":
                if "exclusivity_action" not in ev:
                    self.err("schema.required", f"{path}.exclusivity_action", "exclusivity_action is required on exclusivity_changed.", event_id=eid)
                else:
                    if self._check_enum(ev["exclusivity_action"], spec.EXCLUSIVITY_ACTIONS, f"{path}.exclusivity_action", label="exclusivity_action", event_id=eid):
                        act = ev["exclusivity_action"]
                        if act in {"granted", "extended"} and (is_target or (party is not None and role not in spec.BIDDER_ROLES)):
                            self.err(
                                "event.party_role",
                                f"{path}.party_id",
                                f"exclusivity_changed({act}) requires a bidder or cohort party_id (never 'target'); got {party_id!r}.",
                                event_id=eid,
                            )
                        if act == "requested" and valid_proc and isinstance(party_id, str) and eff_sort is not None:
                            excl_req_events.append((path, proc_id, party_id, eff_sort, eid or f"#{idx + 1}"))
                if "exclusivity_days" in ev:
                    days = ev["exclusivity_days"]
                    if not _is_int(days) or days < 1:
                        self.err("schema.type", f"{path}.exclusivity_days", f"exclusivity_days must be an integer >= 1; got {days!r}.", event_id=eid)

            elif valid_etype and etype == "differential_info":
                if "info_kind" not in ev:
                    self.err("schema.required", f"{path}.info_kind", "info_kind is required on differential_info.", event_id=eid)
                else:
                    self._check_enum(ev["info_kind"], spec.INFO_KINDS, f"{path}.info_kind", label="info_kind", event_id=eid)
                recips: list[str] = []
                excls: list[str] = []
                if "recipient_party_ids" not in ev:
                    self.err("schema.required", f"{path}.recipient_party_ids", "recipient_party_ids is required on differential_info.", event_id=eid)
                else:
                    recips = self._check_party_fk_list(
                        ev["recipient_party_ids"], f"{path}.recipient_party_ids", party_by_id, allowed_roles=spec.BIDDER_ROLES, event_id=eid
                    )
                if "excluded_party_ids" in ev:
                    excls = self._check_party_fk_list(
                        ev["excluded_party_ids"], f"{path}.excluded_party_ids", party_by_id, allowed_roles=spec.BIDDER_ROLES, event_id=eid
                    )
                overlap = sorted(set(recips) & set(excls))
                if overlap:
                    self.err("differential_info.party_overlap", path, f"Party ID(s) in both recipient_party_ids and excluded_party_ids: {overlap}.", event_id=eid)

            elif valid_etype and etype == "other_material_event":
                if "material_kind" not in ev:
                    self.err("schema.required", f"{path}.material_kind", "material_kind is required on other_material_event.", event_id=eid)
                else:
                    self._check_enum(ev["material_kind"], spec.MATERIAL_KINDS, f"{path}.material_kind", label="material_kind", event_id=eid)

            elif valid_etype and etype == "merger_agreement_signed":
                signing_events.append((idx, ev))
                if "whole_company_signing" in ev and ev["whole_company_signing"] is not False:
                    self.err(
                        "schema.type",
                        f"{path}.whole_company_signing",
                        "whole_company_signing must be boolean false when present (omit when true).",
                        event_id=eid,
                    )
                if ev.get("stage") == "pre" and ev.get("whole_company_signing") is not False:
                    self.err(
                        "round.signing_in_pre",
                        f"{path}.stage",
                        "Whole-company merger_agreement_signed is forbidden in stage 'pre'; assign it to a numbered round_id (or stage 'post' for a post-signing amendment).",
                        event_id=eid,
                    )

            elif valid_etype and etype == "merger_announced":
                announced_events.append(idx)

            # High-signal chronological lint tracking (4 advisory warnings + lapse_inferred date)
            if valid_proc and valid_etype:
                is_post_stage = ev.get("stage") == "post"
                if eff_sort is not None:
                    proc_first_date.setdefault(proc_id, (eff_sort, eid or f"#{idx + 1}"))
                    if etype == "process_restarted" and proc_id not in proc_restart_event:
                        proc_restart_event[proc_id] = (eff_sort, eid or f"#{idx + 1}")
                if etype == "deadline_set" and eff_sort is not None:
                    prev_dl_d = round_last_date.get((proc_id, rid)) if (has_round and isinstance(rid, str) and rid) else proc_last_date_any.get(proc_id)
                    if prev_dl_d is not None and (eff_sort - prev_dl_d).days >= 30:
                        self.warn(
                            "round.deadline_set_gap_30d",
                            path,
                            f"deadline_set follows a {(eff_sort - prev_dl_d).days}-day gap (>=30 days) since {prev_dl_d}; verify whether this opened a new round (pause_reopen).",
                            event_id=eid,
                        )
                if not is_post_stage:
                    if etype == "exclusivity_changed" and ev.get("exclusivity_action") == "granted":
                        final_triggers.append((path, proc_id, eid or f"#{idx + 1}", "exclusivity_changed(granted)"))
                        if isinstance(party_id, str) and not is_target:
                            proc_last_excl_grantee[proc_id] = party_id
                    elif etype == "other_material_event" and ev.get("material_kind") == "preferred_bidder":
                        final_triggers.append((path, proc_id, eid or f"#{idx + 1}", "preferred_bidder"))
                    if etype == "exclusivity_changed" and ev.get("exclusivity_action") == "ended" and has_round and isinstance(rid, str) and rid:
                        ended_pid = party_id if (isinstance(party_id, str) and not is_target) else proc_last_excl_grantee.get(proc_id)
                        round_excl_ended[(proc_id, rid)] = ended_pid
                    elif (
                        has_round
                        and isinstance(rid, str)
                        and (proc_id, rid) in round_excl_ended
                        and etype in {"contact", "target_interest", "nda_signed", "stage_admission"}
                        and role in spec.BIDDER_ROLES
                        and isinstance(party_id, str)
                        and (round_excl_ended[(proc_id, rid)] is None or party_id != round_excl_ended[(proc_id, rid)])
                    ):
                        self.warn(
                            "round.post_exclusivity_outreach_same_round",
                            path,
                            f"Outreach ({etype}) to {party_id!r} in round {rid!r} follows exclusivity_changed(ended) without opening a new round (ended_exclusivity_reopen).",
                            event_id=eid,
                        )
                    is_partial_ev = etype == "other_scope_bid" or bool(party and party.get("scope_only_partial") is True)
                    if not is_partial_ev and proc_id not in proc_signed:
                        if (
                            eff_sort is not None
                            and proc_id in proc_has_bidder_ev
                            and not proc_live_parties[proc_id]
                            and proc_id in proc_last_date
                            and (eff_sort - proc_last_date[proc_id]).days >= 90
                        ):
                            gap_d = (eff_sort - proc_last_date[proc_id]).days
                            self.warn(
                                "process.zero_live_gap_90d",
                                path,
                                f"Process {proc_id!r} has a {gap_d}-day zero-live acquirer gap (>=90 days) since {proc_last_date[proc_id]}; verify whether this starts a new process (lapse_inferred).",
                                event_id=eid,
                            )
                        if eff_sort is not None:
                            proc_last_date[proc_id] = eff_sort
                        if role in spec.BIDDER_ROLES and isinstance(party_id, str):
                            proc_has_bidder_ev.add(proc_id)
                            if etype in {"nda_signed", "bid", "bid_reaffirmed", "stage_admission", "re_entered"}:
                                proc_live_parties[proc_id].add(party_id)
                                if is_cohort and isinstance(ev.get("count"), dict) and ev["count"].get("kind") == "exact" and isinstance(ev["count"].get("n"), int):
                                    proc_cohort_exact_rem.setdefault((proc_id, party_id), int(ev["count"]["n"]))
                            elif etype in spec.EXIT_EVENT_TYPES:
                                if not is_cohort:
                                    proc_live_parties[proc_id].discard(party_id)
                                elif isinstance(ev.get("count"), dict):
                                    ck = ev["count"].get("kind")
                                    if ck == "cohort_remainder":
                                        proc_live_parties[proc_id].discard(party_id)
                                        proc_cohort_exact_rem.pop((proc_id, party_id), None)
                                    elif ck == "exact" and isinstance(ev["count"].get("n"), int) and (proc_id, party_id) in proc_cohort_exact_rem:
                                        proc_cohort_exact_rem[(proc_id, party_id)] -= int(ev["count"]["n"])
                                        if proc_cohort_exact_rem[(proc_id, party_id)] <= 0:
                                            proc_live_parties[proc_id].discard(party_id)
                                            proc_cohort_exact_rem.pop((proc_id, party_id), None)
                            elif etype == "bidding_group_changed" and isinstance(ev.get("group_change"), dict):
                                raw_f = ev["group_change"].get("from_party_ids")
                                raw_t = ev["group_change"].get("to_party_ids")
                                gc_f = [x for x in raw_f if isinstance(x, str)] if isinstance(raw_f, list) else []
                                gc_t = [x for x in raw_t if isinstance(x, str)] if isinstance(raw_t, list) else []
                                had_live = any(x in proc_live_parties[proc_id] for x in gc_f) or any(
                                    party_by_id.get(u, {}).get("role") == "cohort" for u in proc_live_parties[proc_id]
                                )
                                for x in gc_f:
                                    if x not in gc_t:
                                        proc_live_parties[proc_id].discard(x)
                                if had_live:
                                    proc_live_parties[proc_id].update(gc_t)
                            elif etype == "merger_agreement_signed" and ev.get("whole_company_signing") is not False:
                                proc_signed.add(proc_id)
                                proc_live_parties[proc_id].clear()
                        elif etype == "process_terminated":
                            proc_live_parties[proc_id].clear()
                            proc_signed.add(proc_id)
                if eff_sort is not None:
                    proc_last_date_any[proc_id] = eff_sort
                    if has_round and isinstance(rid, str) and rid:
                        round_last_date[(proc_id, rid)] = eff_sort

            if (
                valid_proc
                and valid_etype
                and (etype in spec.EXIT_EVENT_TYPES or etype == "re_entered")
                and isinstance(party_id, str)
                and not is_target
            ):
                party_resets[(proc_id, party_id)].append((idx, eid or f"#{idx + 1}", etype))
                latest_priced_bid.pop((proc_id, party_id), None)

        # Post-pass: alternative_to FK verification (can reference earlier or later simultaneous bid)
        for path, eid, ev in alt_refs:
            ref = ev["alternative_to"]
            target = event_by_id.get(ref)
            if ref == ev.get("id"):
                self.err("fk.alternative_to_self", f"{path}.alternative_to", "alternative_to cannot reference the same event.", event_id=eid)
            elif target is None:
                self.err("fk.alternative_to", f"{path}.alternative_to", f"Unknown alternative_to event_id {ref!r}.", event_id=eid)
            elif _str_or_none(target.get("event_type")) not in spec.BID_EVENT_TYPES:
                self.err("fk.alternative_to_type", f"{path}.alternative_to", f"alternative_to {ref!r} points to non-bid {target.get('event_type')!r}.", event_id=eid)
            elif target.get("process_id") != ev.get("process_id"):
                self.err("fk.alternative_to_process", f"{path}.alternative_to", f"alternative_to {ref!r} must be in the same process.", event_id=eid)
            elif target.get("party_id") != ev.get("party_id"):
                self.warn("bid.alternative_different_party", f"{path}.alternative_to", f"alternative_to {ref!r} belongs to a different party ({target.get('party_id')!r}).", event_id=eid)

        # Duplicate exclusivity request warning
        for path, proc_id, pid, day, eid in excl_req_events:
            bid_id = bid_excl_requests.get((proc_id, pid, day))
            if bid_id is not None:
                self.warn(
                    "exclusivity.duplicate_request",
                    path,
                    f"exclusivity_changed(requested) shares date and party with bid {bid_id!r} which already codes exclusivity; remove if redundant.",
                    event_id=eid,
                )

        # Unflagged partial-only party advisory warning
        for pid, ev_types in party_events.items():
            party = party_by_id.get(pid, {})
            if (
                party.get("scope_only_partial") is not True
                and "other_scope_bid" in ev_types
                and not (ev_types & spec.WHOLE_BID_EVENT_TYPES)
                and (ev_types - {"other_scope_bid"})
                and pid not in party_pivoted
            ):
                self.warn(
                    "domain.partial_only_unflagged",
                    f"parties[{pid}]",
                    f"Party {pid!r} has other_scope_bid and non-partial events with zero whole-company bids; verify whether it should be scope_only_partial: true or pivoted via withdrew(scope_pivot_partial: true).",
                )

        return {
            "event_by_id": event_by_id,
            "used_processes": used_processes,
            "round_events": round_events,
            "signing_events": signing_events,
            "announced_events": announced_events,
            "whole_company_bid_count": whole_company_bid_count,
            "inferred_round_openings": inferred_round_openings,
            "proc_restart_event": proc_restart_event,
            "proc_first_date": proc_first_date,
            "final_triggers": final_triggers,
        }

    def _check_questions(
        self,
        questions: Any,
        *,
        event_by_id: dict[str, dict[str, Any]],
        process_by_id: dict[str, dict[str, Any]],
        round_by_id: dict[str, dict[str, Any]],
        inferred_round_openings: bool,
    ) -> None:
        if not isinstance(questions, list):
            self.err("schema.type", "questions", f"Expected array for 'questions'; got {type(questions).__name__}.")
            return

        seen_ids: set[str] = set()
        substantive_count = 0
        process_count = 0

        for idx, q in enumerate(questions):
            path = f"questions[{idx}]"
            if not isinstance(q, dict):
                self.err("schema.type", path, f"Expected object; got {type(q).__name__}.")
                continue
            self._check_additional_and_required(q, path, spec.QUESTION_FIELDS, spec.QUESTION_REQUIRED_FIELDS)

            qid = q.get("id")
            if "id" in q and self._check_nonempty_str(qid, f"{path}.id", pattern=spec.QUESTION_ID_RE, label="question id"):
                if qid in seen_ids:
                    self.err("id.duplicate", f"{path}.id", f"Duplicate question id {qid!r}.")
                else:
                    seen_ids.add(qid)

            kind = q.get("kind")
            if "kind" in q and self._check_enum(kind, spec.QUESTION_KINDS, f"{path}.kind", label="question kind"):
                if kind == "substantive":
                    substantive_count += 1
                elif kind == "process":
                    process_count += 1

            for field_name in ("question", "recommended_answer", "rationale", "impact", "omitted_source_ref"):
                if field_name in q:
                    self._check_nonempty_str(q[field_name], f"{path}.{field_name}", label=field_name)

            if "pages" in q:
                self._check_str_list(q["pages"], f"{path}.pages", label="page")

            if "event_ids" in q:
                eids = self._check_str_list(q["event_ids"], f"{path}.event_ids", pattern=spec.EVENT_ID_RE, unique=True, label="event_id")
                for e_idx, ref in enumerate(eids):
                    if ref not in event_by_id:
                        self.err("fk.event_id", f"{path}.event_ids[{e_idx}]", f"Unknown event_id {ref!r}.")

            if "event_ids" not in q and "omitted_source_ref" not in q:
                self.warn("questions.no_anchor", path, "Question has neither event_ids nor omitted_source_ref.")

        if substantive_count > spec.SUBSTANTIVE_QUESTION_CAP:
            self.err(
                "questions.substantive_cap",
                "questions",
                f"Found {substantive_count} substantive questions; maximum allowed is {spec.SUBSTANTIVE_QUESTION_CAP}.",
            )
        if process_count > 1:
            self.warn("questions.multiple_process", "questions", f"Found {process_count} process questions; expected at most 1.")

        trigger5 = any(_str_or_none(r.get("opening_trigger")) in spec.PROCESS_QUESTION_TRIGGERS for r in round_by_id.values())
        if (len(process_by_id) > 1 or trigger5 or inferred_round_openings) and process_count == 0:
            self.warn(
                "questions.process_missing",
                "questions",
                "Multiple processes, Trigger-5 reopen, or inferred round opening present, but no kind=='process' question was included.",
            )

    def _check_cross_table(
        self,
        *,
        deal: Any,
        process_by_id: dict[str, dict[str, Any]],
        round_by_id: dict[str, dict[str, Any]],
        party_by_id: dict[str, dict[str, Any]],
        ev_info: dict[str, Any],
    ) -> None:
        if not ev_info:
            return

        # 1. Unused processes & lapse_inferred >= 90-day arithmetic check
        used_procs: set[str] = ev_info["used_processes"]
        proc_restart_event: dict[str, tuple[dt.date, str]] = ev_info.get("proc_restart_event", {})
        proc_first_date: dict[str, tuple[dt.date, str]] = ev_info.get("proc_first_date", {})
        for pid, proc in process_by_id.items():
            if pid not in used_procs:
                self.err("process.unused", f"processes[{pid}]", f"Process {pid!r} has zero events in events[].")
            if proc.get("restart_basis") == "lapse_inferred":
                last_d = spec.parse_iso_date(proc.get("last_acquirer_contact_date"))
                restart_info = proc_restart_event.get(pid) or proc_first_date.get(pid)
                if last_d is not None and restart_info is not None:
                    restart_d, restart_eid = restart_info
                    gap_days = (restart_d - last_d).days
                    if gap_days < 90:
                        self.err(
                            "process.lapse_under_90_days",
                            f"processes[{pid}].last_acquirer_contact_date",
                            f"Process {pid!r} has restart_basis='lapse_inferred', but gap from last_acquirer_contact_date ({last_d}) to restart ({restart_d}) is {gap_days} day(s) (< 90).",
                            event_id=restart_eid,
                        )

        # 1b. Exclusivity / preferred_bidder with no final round warning
        procs_with_final_round = {
            r_pid
            for r in round_by_id.values()
            if (r_pid := _str_or_none(r.get("process_id"))) is not None
            and _str_or_none(r.get("finality")) in {"announced_final", "inferred_final"}
        }
        for path, pid, eid, label in ev_info.get("final_triggers", ()):
            if pid not in procs_with_final_round:
                self.warn(
                    "round.exclusivity_without_final_round",
                    path,
                    f"Process {pid!r} has {label} ({eid}) with no final round ('announced_final' or 'inferred_final'); verify finality or whether an inferred_final round opened.",
                    event_id=eid,
                )

        # 2. Every round has exactly one round_opened and it is the first event in that round
        round_events: dict[str, list[tuple[int, str, str]]] = ev_info["round_events"]
        for rid in round_by_id:
            evs = round_events.get(rid, [])
            if not evs:
                self.err("rounds.unused", f"rounds[{rid}]", f"Round {rid!r} has zero events in events[].")
                continue
            openings = [item for item in evs if item[2] == "round_opened"]
            if len(openings) != 1:
                self.err(
                    "rounds.opening_count",
                    f"rounds[{rid}]",
                    f"Round {rid!r} has {len(openings)} round_opened event(s); expected exactly 1.",
                )
            elif openings[0][0] != evs[0][0]:
                self.err(
                    "rounds.opening_order",
                    f"rounds[{rid}]",
                    f"round_opened ({openings[0][1]}) must be the first event assigned to round {rid!r}.",
                    event_id=openings[0][1],
                )

        # 3. Deal-level conditional requirements (acquirer_id, signed_date, announced_date, non_whole_scope_note)
        if isinstance(deal, dict):
            signing_events: list[tuple[int, dict[str, Any]]] = ev_info["signing_events"]
            announced_events: list[int] = ev_info["announced_events"]
            whole_bids: int = ev_info["whole_company_bid_count"]

            has_signing = bool(signing_events)
            has_announced = bool(announced_events)

            if has_signing:
                if "acquirer_id" not in deal:
                    self.err("deal.acquirer_required", "deal.acquirer_id", "deal.acquirer_id is required when merger_agreement_signed exists.")
                if "signed_date" not in deal:
                    self.err("deal.signed_date_required", "deal.signed_date", "deal.signed_date is required when merger_agreement_signed exists.")
            else:
                if "acquirer_id" in deal:
                    self.err("deal.acquirer_forbidden", "deal.acquirer_id", "deal.acquirer_id must be omitted when no merger_agreement_signed event exists.")
                if "signed_date" in deal:
                    self.err("deal.signed_date_forbidden", "deal.signed_date", "deal.signed_date must be omitted when no merger_agreement_signed event exists.")

            if "acquirer_id" in deal and isinstance(deal["acquirer_id"], str):
                acq = party_by_id.get(deal["acquirer_id"])
                if acq is None:
                    self.err("fk.acquirer_id", "deal.acquirer_id", f"Unknown acquirer_id {deal['acquirer_id']!r}.")
                else:
                    if acq.get("role") != "bidder":
                        self.err("fk.acquirer_role", "deal.acquirer_id", f"deal.acquirer_id must have role 'bidder'; got {acq.get('role')!r}.")
                    if acq.get("scope_only_partial") is True:
                        self.err("domain.scope_only_partial", "deal.acquirer_id", f"scope_only_partial party {deal['acquirer_id']!r} cannot be deal.acquirer_id.")
                    if signing_events and signing_events[-1][1].get("party_id") != deal["acquirer_id"]:
                        self.warn(
                            "deal.acquirer_signer_mismatch",
                            "deal.acquirer_id",
                            f"deal.acquirer_id ({deal['acquirer_id']!r}) differs from last merger_agreement_signed party_id ({signing_events[-1][1].get('party_id')!r}).",
                        )

            if has_announced and "announced_date" not in deal:
                self.err("deal.announced_date_required", "deal.announced_date", "deal.announced_date is required when merger_announced exists.")
            elif not has_announced and "announced_date" in deal:
                self.err("deal.announced_date_forbidden", "deal.announced_date", "deal.announced_date must be omitted when no merger_announced event exists.")

            if whole_bids == 0 and "non_whole_scope_note" not in deal:
                self.err("deal.non_whole_scope_required", "deal.non_whole_scope_note", "deal.non_whole_scope_note is required when the deal has zero whole-company bids.")
            elif whole_bids > 0 and "non_whole_scope_note" in deal:
                self.err("deal.non_whole_scope_forbidden", "deal.non_whole_scope_note", "deal.non_whole_scope_note must be omitted when whole-company bids exist.")

    # ---- Orchestration ----
    def run(self) -> ValidationReport:
        if not isinstance(self.data, dict):
            self.err("schema.root_type", "$", f"Root JSON value must be an object; got {type(self.data).__name__}.")
            return self._build_report()

        self._check_additional_and_required(self.data, "$", spec.TOP_LEVEL_FIELDS, spec.TOP_LEVEL_REQUIRED)

        if "schema_version" in self.data and self.data["schema_version"] != spec.SCHEMA_VERSION:
            self.err(
                "schema.version",
                "schema_version",
                f"Expected schema_version {spec.SCHEMA_VERSION!r}; got {self.data['schema_version']!r}.",
            )

        filing_date = self._check_deal(self.data["deal"]) if "deal" in self.data else None
        process_by_id = self._check_processes(self.data["processes"]) if "processes" in self.data else {}
        round_by_id = self._check_rounds(self.data.get("rounds"), process_by_id) if "rounds" in self.data else {}
        party_by_id = self._check_parties(self.data["parties"]) if "parties" in self.data else {}

        ev_info = (
            self._check_events(
                self.data["events"],
                process_by_id=process_by_id,
                round_by_id=round_by_id,
                party_by_id=party_by_id,
                filing_date=filing_date,
            )
            if "events" in self.data
            else {}
        )
        self._check_cross_table(
            deal=self.data.get("deal"),
            process_by_id=process_by_id,
            round_by_id=round_by_id,
            party_by_id=party_by_id,
            ev_info=ev_info,
        )
        if "questions" in self.data:
            self._check_questions(
                self.data["questions"],
                event_by_id=ev_info.get("event_by_id", {}),
                process_by_id=process_by_id,
                round_by_id=round_by_id,
                inferred_round_openings=bool(ev_info.get("inferred_round_openings")),
            )

        return self._build_report()

    def _build_report(self) -> ValidationReport:
        ok = len(self.mechanical_errors) == 0
        if not ok:
            status = "fail"
        elif self.semantic_warnings:
            status = "pass_with_warnings"
        else:
            status = "pass"
        return ValidationReport(
            schema_version=spec.SCHEMA_VERSION,
            ok=ok,
            fatal=False,
            status=status,
            input_path=self.input_path,
            filing_path=self.filing_path,
            mechanical_errors=self.mechanical_errors,
            semantic_warnings=self.semantic_warnings,
            quote_stats=QuoteStats(
                checked=self.filing_texts is not None,
                total_events=self.quotes_total,
                matched=self.quotes_matched,
                unmatched=self.quotes_unmatched,
            ),
        )


# ---------------------------------------------------------------------------
# Public validation entry points
# ---------------------------------------------------------------------------
def validate_ledger(
    data: Any,
    *,
    filing_path: Path | str | None = None,
    filing_texts: tuple[str, ...] | None = None,
    input_path: Path | str | None = None,
) -> ValidationReport:
    """Validate an in-memory ``ledger-json-v1`` dict (optionally verifying quotes against HTML)."""
    in_str = str(input_path) if input_path is not None else None
    fil_str = str(filing_path) if filing_path is not None else None

    if filing_texts is None and filing_path is not None:
        try:
            filing_texts = load_filing_texts(filing_path)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return ValidationReport(
                schema_version=spec.SCHEMA_VERSION,
                ok=False,
                fatal=True,
                status="error",
                input_path=in_str,
                filing_path=fil_str,
                mechanical_errors=[
                    ValidationIssue(
                        "error",
                        "mechanical",
                        "input.filing_unreadable",
                        "$",
                        f"Could not parse filing HTML: {type(exc).__name__}: {exc}",
                    )
                ],
            )

    validator = LedgerValidator(
        data,
        filing_texts=filing_texts,
        input_path=in_str,
        filing_path=fil_str,
    )
    return validator.run()


def validate_file(
    json_path: Path | str,
    *,
    filing_path: Path | str | None = None,
    filing_texts: tuple[str, ...] | None = None,
    out_dir: Path | str | None = None,
    report_path: Path | str | None = None,
    mechanical_errors_path: Path | str | None = None,
) -> ValidationReport:
    """Load and validate a ``ledger-json-v1`` file, optionally emitting reports."""
    path = Path(json_path)
    fil_str = str(filing_path) if filing_path is not None else None
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        report = ValidationReport(
            schema_version=spec.SCHEMA_VERSION,
            ok=False,
            fatal=True,
            status="error",
            input_path=str(path),
            filing_path=fil_str,
            mechanical_errors=[
                ValidationIssue(
                    "error",
                    "mechanical",
                    "input.file_unreadable",
                    "$",
                    f"Could not read JSON file: {type(exc).__name__}: {exc}",
                )
            ],
        )
    else:
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            report = ValidationReport(
                schema_version=spec.SCHEMA_VERSION,
                ok=False,
                fatal=True,
                status="error",
                input_path=str(path),
                filing_path=fil_str,
                mechanical_errors=[
                    ValidationIssue(
                        "error",
                        "mechanical",
                        "input.json_invalid",
                        "$",
                        f"Invalid JSON syntax at line {exc.lineno}, column {exc.colno}: {exc.msg}",
                    )
                ],
            )
        else:
            report = validate_ledger(
                data,
                filing_path=filing_path,
                filing_texts=filing_texts,
                input_path=path,
            )

    if out_dir is not None:
        out = Path(out_dir)
        report.write_report(out / "validation_report.json")
        report.write_mechanical_errors(out / "mechanical_errors.json")
    if report_path is not None:
        report.write_report(report_path)
    if mechanical_errors_path is not None:
        report.write_mechanical_errors(mechanical_errors_path)
    return report
