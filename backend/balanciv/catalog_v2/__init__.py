"""Canonical Mapping Catalog v2.0 package (232 selectable + 20 derived + 54 legacy aliases)."""

from balanciv.catalog_v2.data import (
    ALL_CATALOG_V2,
    CATALOG_BY_CODE,
    CATALOG_VERSION,
    DERIVED_LINES_V2,
    FAMILY_META,
    LEGACY_54_MAP,
    SELECTABLE_CATALOG_V2,
    TAXONOMY_VERSION,
    CatalogEntryV2,
)
from balanciv.catalog_v2.guards import (
    GuardResult,
    build_catalog_response,
    evaluate_c1_to_c12,
    format_report_preview,
    resolve_legacy_alias,
)
from balanciv.catalog_v2.resolver import (
    AUTO_ACCEPT_MARGIN,
    AUTO_ACCEPT_MIN,
    WEIGHTS,
    ResolveCandidateV2,
    auto_accept_v2,
    normalise,
    resolve_v2,
)
from balanciv.catalog_v2.schema import (
    CATALOG_V2_SCHEMA_SQL,
    persist_mapping_confirmation,
    seed_catalog_v2,
)

__all__ = [
    "ALL_CATALOG_V2",
    "AUTO_ACCEPT_MARGIN",
    "AUTO_ACCEPT_MIN",
    "CATALOG_BY_CODE",
    "CATALOG_V2_SCHEMA_SQL",
    "CATALOG_VERSION",
    "DERIVED_LINES_V2",
    "FAMILY_META",
    "LEGACY_54_MAP",
    "SELECTABLE_CATALOG_V2",
    "TAXONOMY_VERSION",
    "WEIGHTS",
    "CatalogEntryV2",
    "GuardResult",
    "ResolveCandidateV2",
    "auto_accept_v2",
    "build_catalog_response",
    "evaluate_c1_to_c12",
    "format_report_preview",
    "normalise",
    "persist_mapping_confirmation",
    "resolve_legacy_alias",
    "resolve_v2",
    "seed_catalog_v2",
]
