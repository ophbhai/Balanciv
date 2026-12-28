"""6-level scale hierarchy, R01 XBRL precision guard, and ``value_kind`` isolation."""

from __future__ import annotations

import re
from collections.abc import Sequence

from balanciv.compiler.models import (
    CompilerFlag,
    GridLike,
    ScaleDecision,
    TextLineLike,
    ValueKind,
)
from balanciv.kernel.money import quantum_minor, to_base_minor
from balanciv.kernel.numeric import ParsedAmount

SCALE_POW10: dict[str, int] = {
    "rupees": 0,
    "thousands": 3,
    "lakhs": 5,
    "millions": 6,
    "crores": 7,
}

_SCALE_PATTERNS: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    (
        "crores",
        7,
        re.compile(
            r"\b(?:in\s+)?(?:inr|rs\.?|₹|amounts?|figures?)?\s*(?:in\s+)?(?:crores?|crs?\.?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "millions",
        6,
        re.compile(
            r"\b(?:in\s+)?(?:inr|rs\.?|₹|amounts?|figures?)?\s*(?:in\s+)?(?:millions?|mn\.?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "lakhs",
        5,
        re.compile(
            r"\b(?:in\s+)?(?:inr|rs\.?|₹|amounts?|figures?)?\s*(?:in\s+)?(?:lakhs?|lacs?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "thousands",
        3,
        re.compile(r"(?:\b(?:in\s+)?thousands?\b|'000s?\b)", re.IGNORECASE),
    ),
    (
        "rupees",
        0,
        re.compile(
            r"(?:\(\s*(?:in\s+)?(?:rs\.?|inr|₹|rupees)\s*\)|\b(?:in|amounts?\s+in|figures?\s+in)\s+(?:rs\.?|inr|rupees|actuals?|units?)\b)",
            re.IGNORECASE,
        ),
    ),
)

_EPS_SECTION_RE = re.compile(r"\bearnings?\s+per\s+(?:equity\s+)?share\b|\beps\b", re.IGNORECASE)
_PER_SHARE_UNIT_RE = re.compile(r"\bper\s+share\b", re.IGNORECASE)
_PER_SHARE_LABEL_RE = re.compile(
    r"\b(per\s+share|basic\s+eps|diluted\s+eps|face\s+value|nominal\s+value|"
    r"dividend\s+per\s+share|book\s+value\s+per\s+share|eps)\b",
    re.IGNORECASE,
)
_BARE_BASIC_DILUTED_RE = re.compile(r"^\s*(?:basic|diluted)(?:\s*\([^)]*\))?\s*$", re.IGNORECASE)
_COUNT_RE = re.compile(
    r"\b(number\s+of\s+shares|weighted\s+average\s+number|no\.?\s*of\s+shares|"
    r"nos\.?\s*of\s+shares|share\s+count|headcount|number\s+of\s+employees)\b|"
    r"\(\s*in\s+nos\.?\s*\)",
    re.IGNORECASE,
)
_RATIO_RE = re.compile(
    r"\b(ratio|times|days|turnover|coverage|multiple|x)\b|\(\s*(?:times|days|ratio)\s*\)",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"(%|\bpercentage\b|\bpercent\b|\(\s*%\s*\)|\bmargin\s*%)", re.IGNORECASE)
_MEMO_RE = re.compile(
    r"^(?:memo(?:randum)?\s*:|of\s+which\b)|"
    r"\b(contingent\s+liabilities|capital\s+commitments|memorandum\s+item)\b",
    re.IGNORECASE,
)


def detect_scale_from_text(text: str) -> tuple[str, int] | None:
    """Detect a scale declaration token from header/banner/label wording (never mutates)."""
    if not text or not text.strip():
        return None
    for label, pow10, pattern in _SCALE_PATTERNS:
        if pattern.search(text):
            return label, pow10
    return None


def _is_xbrl_r01_grid(grid: GridLike) -> bool:
    meta = dict(grid.metadata)
    return meta.get("r01_full_amount") == "true"


def resolve_table_scale(
    grid: GridLike,
    text_lines: Sequence[TextLineLike] = (),
    workbook_metadata_text: str = "",
) -> tuple[ScaleDecision | None, dict[int, ScaleDecision], list[CompilerFlag]]:
    """Resolve Levels 3-6 scale evidence and detect conflicts (``SCALE_UNCLEAR``)."""
    flags: list[CompilerFlag] = []
    if _is_xbrl_r01_grid(grid):
        # R01: XBRL instance facts are FULL amounts; scale_pow10 = 0!
        return (
            ScaleDecision(
                level=0,
                source="XBRL_R01_FULL_AMOUNT",
                label="rupees",
                scale_pow10=0,
                decimals=0,
                exact=True,
                conflict=False,
            ),
            {},
            flags,
        )

    # Level 3: Column headers.
    col_scales: dict[int, ScaleDecision] = {}
    for col_idx, hdr in enumerate(grid.composite_headers, start=1):
        hit = detect_scale_from_text(hdr)
        if hit is not None:
            col_scales[col_idx] = ScaleDecision(
                level=3,
                source="COLUMN_HEADER",
                label=hit[0],
                scale_pow10=hit[1],
            )

    # Level 4: Statement title & non-table TextLine banners (matching sheet/page).
    l4_candidates: list[tuple[str, int, str]] = []
    for candidate_text in (grid.title or "", grid.scale_hint or ""):
        hit = detect_scale_from_text(candidate_text)
        if hit is not None:
            l4_candidates.append((hit[0], hit[1], candidate_text))
    for ln in text_lines:
        if grid.page is not None and ln.page is not None and ln.page != grid.page:
            continue
        if grid.page is None and ln.sheet is not None and ln.sheet != grid.sheet_or_page:
            continue
        hit = detect_scale_from_text(ln.text)
        if hit is not None:
            l4_candidates.append((hit[0], hit[1], ln.text))

    # Level 5: Sheet header cells (scan top 15 physical rows).
    l5_candidates: list[tuple[str, int, str]] = []
    header_set = set(grid.header_rows)
    for cell in grid.cells:
        if cell.row > 15 or cell.row in header_set:
            continue
        # Only inspect banner-like / non-numeric header rows (avoid row-level overrides in L5).
        if cell.col == 1 and re.search(
            r"\b(eps|per\s+share|basic|diluted)\b", cell.raw_text, re.IGNORECASE
        ):
            continue
        hit = detect_scale_from_text(cell.raw_text)
        if hit is not None:
            l5_candidates.append((hit[0], hit[1], cell.raw_text))

    # Level 6: Workbook metadata / cover note.
    l6_hit = detect_scale_from_text(workbook_metadata_text)

    # Detect conflicting table-wide unit declarations (e.g., Title=Crores vs Header=Lakhs).
    l3_pows = {d.scale_pow10 for d in col_scales.values()}
    l4_pows = {p for _lbl, p, _txt in l4_candidates}
    l5_pows = {p for _lbl, p, _txt in l5_candidates}

    conflict = False
    if len(l3_pows) > 1 or len(l4_pows) > 1 or len(l5_pows) > 1:
        conflict = True
    elif l3_pows and l4_pows and l3_pows != l4_pows:
        conflict = True
    elif l3_pows and l5_pows and l3_pows != l5_pows:
        conflict = True
    elif l4_pows and l5_pows and l4_pows != l5_pows:
        conflict = True

    chosen: ScaleDecision | None = None
    if l3_pows:
        first_col = min(col_scales)
        base = col_scales[first_col]
        chosen = ScaleDecision(
            level=base.level,
            source=base.source,
            label=base.label,
            scale_pow10=base.scale_pow10,
            conflict=conflict,
        )
    elif l4_candidates:
        lbl, pow10, _txt = l4_candidates[0]
        chosen = ScaleDecision(
            level=4,
            source="TITLE_BANNER",
            label=lbl,
            scale_pow10=pow10,
            conflict=conflict,
        )
    elif l5_candidates:
        lbl, pow10, _txt = l5_candidates[0]
        chosen = ScaleDecision(
            level=5,
            source="SHEET_HEADER_CELL",
            label=lbl,
            scale_pow10=pow10,
            conflict=conflict,
        )
    elif l6_hit is not None:
        chosen = ScaleDecision(
            level=6,
            source="WORKBOOK_METADATA",
            label=l6_hit[0],
            scale_pow10=l6_hit[1],
            conflict=conflict,
        )

    if conflict:
        col_scales = {
            c: ScaleDecision(
                level=d.level,
                source=d.source,
                label=d.label,
                scale_pow10=d.scale_pow10,
                decimals=d.decimals,
                exact=d.exact,
                conflict=True,
            )
            for c, d in col_scales.items()
        }
        flags.append(
            CompilerFlag(
                code="SCALE_UNCLEAR",
                severity="ERROR",
                message=(
                    "ERR-009: Conflicting unit scale declarations detected across "
                    "title/banner/column headers; constraints referencing this table are deferred."
                ),
                sheet_or_page=grid.sheet_or_page,
                details={
                    "header_scales": sorted(l3_pows),
                    "banner_scales": sorted(l4_pows),
                    "sheet_header_scales": sorted(l5_pows),
                },
            )
        )

    return chosen, col_scales, flags


def resolve_cell_scale(
    *,
    row_label: str,
    parsed: ParsedAmount | None,
    col: int,
    col_scales: dict[int, ScaleDecision],
    table_scale: ScaleDecision | None,
    cell_metadata: dict[str, str],
) -> ScaleDecision:
    """Resolve the single winning scale decision for one cell (hierarchy Levels 1 -> 6)."""
    # XBRL R01 exception: instance fact values are FULL amounts; decimals sets quantum only!
    if table_scale is not None and table_scale.source == "XBRL_R01_FULL_AMOUNT":
        ix_scale_raw = cell_metadata.get("ixbrl_scale", "").strip()
        decimals_raw = cell_metadata.get("decimals", "").strip()
        if ix_scale_raw and re.fullmatch(r"[+-]?\d+", ix_scale_raw):
            return ScaleDecision(
                level=2,
                source="IXBRL_SCALE_ATTR",
                label=f"10^{ix_scale_raw}",
                scale_pow10=int(ix_scale_raw),
                decimals=0,
                exact=False,
                xbrl_decimals=decimals_raw or None,
            )
        if not decimals_raw or decimals_raw.upper() == "INF":
            return ScaleDecision(
                level=0,
                source="XBRL_R01_FULL_AMOUNT",
                label="rupees",
                scale_pow10=0,
                decimals=0,
                exact=True,
                xbrl_decimals=decimals_raw or "INF",
            )
        try:
            xbrl_dec = int(decimals_raw)
        except ValueError:
            return ScaleDecision(
                level=0,
                source="XBRL_R01_FULL_AMOUNT",
                label="rupees",
                scale_pow10=0,
                decimals=0,
                exact=True,
                xbrl_decimals=decimals_raw,
            )
        return ScaleDecision(
            level=0,
            source="XBRL_R01_FULL_AMOUNT",
            label="rupees",
            scale_pow10=0,
            decimals=xbrl_dec,
            exact=False,
            xbrl_decimals=decimals_raw,
        )

    # Level 1: Row-label unit hint (e.g. "(in Rs.)", "(in lakhs)").
    row_hit = detect_scale_from_text(row_label)
    if row_hit is not None:
        return ScaleDecision(
            level=1,
            source="ROW_LABEL_HINT",
            label=row_hit[0],
            scale_pow10=row_hit[1],
            conflict=False,
        )

    # Level 2: Explicit cell suffix (e.g. "1,200 lakhs", "1.2 Cr").
    if parsed is not None and parsed.suffix_scale_pow10 > 0:
        inv_map = {v: k for k, v in SCALE_POW10.items()}
        return ScaleDecision(
            level=2,
            source="CELL_SUFFIX",
            label=inv_map.get(parsed.suffix_scale_pow10, f"10^{parsed.suffix_scale_pow10}"),
            scale_pow10=parsed.suffix_scale_pow10,
            conflict=False,
        )

    # Level 3: Column header.
    if col in col_scales:
        return col_scales[col]

    # Levels 4-6: Table-level fallback.
    if table_scale is not None:
        return table_scale

    # Default unit scale (unscaled rupees, exact) when no declaration exists anywhere.
    return ScaleDecision(level=0, source="UNSPECIFIED_DEFAULT", label="rupees", scale_pow10=0)


def classify_value_kind(
    *,
    label: str,
    section: str | None,
    has_numeric_value: bool,
    is_percent_token: bool = False,
    in_money_column: bool = True,
) -> ValueKind:
    """Assign ``value_kind`` isolating EPS/shares/ratios/percents/memos from ``MONEY``."""
    stripped = label.strip()
    if _MEMO_RE.search(stripped):
        return "MONEY_MEMO"
    # 1. Row unit hint & 2. Section context & 3. Label patterns.
    if _PER_SHARE_UNIT_RE.search(stripped) or _PER_SHARE_LABEL_RE.search(stripped):
        return "PER_SHARE"
    if _COUNT_RE.search(stripped):
        return "COUNT"
    if section and _EPS_SECTION_RE.search(section):
        stripped_cf = stripped.casefold()
        if (
            _BARE_BASIC_DILUTED_RE.match(stripped)
            or "basic" in stripped_cf
            or "diluted" in stripped_cf
        ):
            return "PER_SHARE"
    if is_percent_token or _PERCENT_RE.search(stripped):
        return "PERCENT"
    if _RATIO_RE.search(stripped):
        return "RATIO"
    if not has_numeric_value:
        return "TEXT"
    if in_money_column:
        return "MONEY"
    return "UNKNOWN"


def scale_money_value(
    parsed: ParsedAmount,
    decision: ScaleDecision,
) -> tuple[int | None, int, bool]:
    """Scale a ``MONEY`` cell into integer paise and rounding quantum via ``K.money``."""
    if parsed.value is None:
        return None, 0, False
    minor, had_subpaise = to_base_minor(parsed.value, decision.scale_pow10)
    # Count display decimals on numeric literal when not XBRL R01.
    if decision.source == "XBRL_R01_FULL_AMOUNT":
        q_minor = quantum_minor(0, decision.decimals, decision.exact)
    else:
        raw_exp = parsed.value.as_tuple().exponent
        frac_digits = max(0, -int(raw_exp)) if isinstance(raw_exp, int) else 0
        # Default quantum uses display scale precision (e.g. 2 decimals for Lakhs/Crores).
        display_dec = max(frac_digits, 2) if decision.scale_pow10 >= 3 else frac_digits
        q_minor = quantum_minor(decision.scale_pow10, display_dec, decision.exact)
    return minor, q_minor, had_subpaise
