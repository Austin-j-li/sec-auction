"""End Result C ``ledger`` package (Layer 1 schema & validation, Layers 2-3 pipeline)."""

from __future__ import annotations

import importlib
from typing import Any

from .derive import (
    DERIVE_VERSION,
    DerivedDeal,
    DeriveError,
    TABLE_SCHEMAS,
    derive_deal,
    derive_file,
)
from .project import (
    FORBIDDEN_OUT,
    UnsafeOutputPathError,
    ensure_safe_output_path,
    project_deal,
    project_html,
    project_xlsx,
)
from .spec import (
    SCHEMA_VERSION,
    build_json_schema,
    export_schema,
    parse_iso_date,
    render_schema_json,
    resolve_bid_terms,
    resolve_event_dates,
    schema_sha256,
    verify_excel_schema_parity,
    write_schema_file,
)
from .store import (
    DEAL_CSV_COLUMNS,
    ESTIMATION_VIEWS,
    STORE_VERSION,
    StoreError,
    build_store,
    resolve_deal_json_inputs,
)
from .validate import (
    LedgerValidator,
    QuoteStats,
    ValidationIssue,
    ValidationReport,
    load_filing_texts,
    quote_in_filing,
    validate_file,
    validate_ledger,
)

_LAZY_COMPARE_EXPORTS = frozenset({
    "compare",
    "compare_packet",
    "compare_sources",
    "cohens_kappa",
    "evaluate_gates",
    "match_bids",
})


def __getattr__(name: str) -> Any:
    if name in _LAZY_COMPARE_EXPORTS:
        mod = importlib.import_module(".compare", __name__)
        if name == "compare":
            return mod
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "DEAL_CSV_COLUMNS",
    "DERIVE_VERSION",
    "DerivedDeal",
    "DeriveError",
    "ESTIMATION_VIEWS",
    "FORBIDDEN_OUT",
    "LedgerValidator",
    "QuoteStats",
    "SCHEMA_VERSION",
    "STORE_VERSION",
    "StoreError",
    "TABLE_SCHEMAS",
    "UnsafeOutputPathError",
    "ValidationIssue",
    "ValidationReport",
    "build_json_schema",
    "build_store",
    "derive_deal",
    "derive_file",
    "ensure_safe_output_path",
    "export_schema",
    "load_filing_texts",
    "parse_iso_date",
    "project_deal",
    "project_html",
    "project_xlsx",
    "quote_in_filing",
    "render_schema_json",
    "resolve_bid_terms",
    "resolve_deal_json_inputs",
    "resolve_event_dates",
    "schema_sha256",
    "validate_file",
    "validate_ledger",
    "verify_excel_schema_parity",
    "write_schema_file",
]
