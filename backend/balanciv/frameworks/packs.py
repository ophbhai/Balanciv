"""P14.1 & P14.3 ReportingFramework packs with effective-date gating and draft protection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

PackStatus = Literal["ACTIVE", "DRAFT"]


@dataclass(frozen=True, slots=True)
class ReportingFramework:
    framework_id: str
    jurisdiction: str
    effective_from: date
    effective_to: date | None
    statement_set: tuple[str, ...]
    presentation_rules: tuple[str, ...]
    taxonomy: str
    fiscal_calendar: str
    currency: str
    number_format: str
    mandatory_ratios: tuple[str, ...]
    audit_rules: tuple[str, ...]
    language: str
    status: PackStatus
    verify_note: str = ""


FRAMEWORK_PACKS: dict[str, ReportingFramework] = {
    "IN_INDAS": ReportingFramework(
        framework_id="IN_INDAS",
        jurisdiction="IN",
        effective_from=date(2016, 4, 1),
        effective_to=None,
        statement_set=("BS", "PNL", "CF", "SOCE", "NOTES"),
        presentation_rules=("Schedule III Division II",),
        taxonomy="mca_indas_pending_verify",
        fiscal_calendar="APR-MAR",
        currency="INR",
        number_format="indian_grouping",
        mandatory_ratios=("current_ratio", "debt_equity", "roe", "net_margin"),
        audit_rules=("TB-001..018", "PS-001..020"),
        language="en-IN",
        status="ACTIVE",
        verify_note="Statutory Schedule III order verified; MCA XBRL concept names [VERIFY].",
    ),
    "IN_IGAAP": ReportingFramework(
        framework_id="IN_IGAAP",
        jurisdiction="IN",
        effective_from=date(2014, 4, 1),
        effective_to=None,
        statement_set=("BS", "PNL", "CF", "NOTES"),
        presentation_rules=("Schedule III Division I",),
        taxonomy="mca_igaap_pending_verify",
        fiscal_calendar="APR-MAR",
        currency="INR",
        number_format="indian_grouping",
        mandatory_ratios=("current_ratio", "debt_equity", "roe"),
        audit_rules=("TB-001..018", "PS-001..020"),
        language="en-IN",
        status="ACTIVE",
        verify_note="Division I presentation rules [VERIFY] latest MCA amendments.",
    ),
    "IFRS_18": ReportingFramework(
        framework_id="IFRS_18",
        jurisdiction="INTL",
        effective_from=date(2027, 1, 1),
        effective_to=None,
        statement_set=("BS", "PNL", "CF", "SOCE", "NOTES"),
        presentation_rules=("Operating/Investing/Financing/IncomeTax/Discontinued",),
        taxonomy="ifrs18_pending_verify",
        fiscal_calendar="JAN-DEC",
        currency="USD",
        number_format="international_grouping",
        mandatory_ratios=("operating_margin", "current_ratio"),
        audit_rules=("PS-001..020",),
        language="en",
        status="DRAFT",
        verify_note="[VERIFY] Official IFRS 18 text & early application rules before activating.",
    ),
    "US_GAAP": ReportingFramework(
        framework_id="US_GAAP",
        jurisdiction="US",
        effective_from=date(2020, 1, 1),
        effective_to=None,
        statement_set=("BS", "PNL", "CF", "SOCE", "NOTES"),
        presentation_rules=("ASC 205-280", "ASC 230"),
        taxonomy="us_gaap_pending_verify",
        fiscal_calendar="JAN-DEC",
        currency="USD",
        number_format="international_grouping",
        mandatory_ratios=("current_ratio", "roe"),
        audit_rules=("PS-001..020",),
        language="en-US",
        status="DRAFT",
        verify_note="[VERIFY] Official FASB/SEC XBRL taxonomy rules before activating.",
    ),
    "UK_FRS": ReportingFramework(
        framework_id="UK_FRS",
        jurisdiction="UK",
        effective_from=date(2015, 1, 1),
        effective_to=None,
        statement_set=("BS", "PNL", "CF", "NOTES"),
        presentation_rules=("FRS 101 / FRS 102 / FRS 105", "Companies Act 2006"),
        taxonomy="uk_frc_pending_verify",
        fiscal_calendar="APR-MAR",
        currency="GBP",
        number_format="international_grouping",
        mandatory_ratios=("current_ratio",),
        audit_rules=("PS-001..020",),
        language="en-GB",
        status="DRAFT",
        verify_note="[VERIFY] FRC FRS 102/101/105 formats before activating.",
    ),
    "JAPAN_GAAP": ReportingFramework(
        framework_id="JAPAN_GAAP",
        jurisdiction="JP",
        effective_from=date(2015, 4, 1),
        effective_to=None,
        statement_set=("BS", "PNL", "CF", "SOCE", "NOTES"),
        presentation_rules=("J-GAAP / IFRS / US GAAP / JMIS selectable",),
        taxonomy="jgaap_edinet_pending_verify",
        fiscal_calendar="APR-MAR",
        currency="JPY",
        number_format="international_grouping",
        mandatory_ratios=("current_ratio",),
        audit_rules=("PS-001..020",),
        language="ja-JP",
        status="DRAFT",
        verify_note="[VERIFY] EDINET/ASBJ taxonomy & formats before activating.",
    ),
    "CHINA_ASBE": ReportingFramework(
        framework_id="CHINA_ASBE",
        jurisdiction="CN",
        effective_from=date(2018, 1, 1),
        effective_to=None,
        statement_set=("BS", "PNL", "CF", "SOCE", "NOTES"),
        presentation_rules=("ASBE current presentation",),
        taxonomy="cn_asbe_pending_verify",
        fiscal_calendar="JAN-DEC",
        currency="CNY",
        number_format="international_grouping",
        mandatory_ratios=("current_ratio",),
        audit_rules=("PS-001..020",),
        language="zh-CN",
        status="DRAFT",
        verify_note="[VERIFY] MOF ASBE formats before activating.",
    ),
}


def select_framework_pack(
    framework_id: str,
    period_start: date,
    *,
    for_final_export: bool = False,
    early_application: bool = False,
) -> ReportingFramework:
    """Select pack enforcing effective-date gating and blocking DRAFT packs on final export."""
    if framework_id not in FRAMEWORK_PACKS:
        raise KeyError(f"Unknown framework pack: {framework_id!r}")
    pack = FRAMEWORK_PACKS[framework_id]
    if period_start < pack.effective_from and not early_application:
        raise ValueError(
            f"Framework {framework_id} is not effective for "
            f"{period_start.isoformat()} (effective_from={pack.effective_from.isoformat()})."
        )
    if pack.effective_to is not None and period_start > pack.effective_to:
        raise ValueError(f"Framework {framework_id} expired on {pack.effective_to.isoformat()}.")
    if for_final_export and pack.status == "DRAFT":
        raise PermissionError(
            f"Framework {framework_id} is DRAFT (pending verification) "
            "and cannot be used for final exports."
        )
    return pack
