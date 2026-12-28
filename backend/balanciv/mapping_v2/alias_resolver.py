"""P8.2/P8.3 alias engine, rule packs, conflict guard & precedence-ordered MappingResolver."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from balanciv.kernel.textnorm import normalize_text

MappingStatus = Literal["MAPPED", "REVIEW", "UNMAPPED"]
NormalBalance = Literal["DEBIT", "CREDIT"]
StatementKind = Literal["BS", "PL", "CF"]


@dataclass(frozen=True, slots=True)
class MappingRule:
    rule_id: str
    version: str
    pattern: str
    node_key: str
    statement: StatementKind
    normal_balance: NormalBalance
    priority: int = 100
    positive_examples: tuple[str, ...] = ()
    negative_examples: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MappingCandidate:
    node_key: str
    method: str
    rule_id: str
    statement: StatementKind
    normal_balance: NormalBalance
    confidence: Decimal


@dataclass(frozen=True, slots=True)
class MappingProposal:
    ledger_name: str
    normalized_name: str
    status: MappingStatus
    chosen_node_key: str | None
    method: str
    matched_rule_id: str | None
    confidence: Decimal
    candidates: tuple[MappingCandidate, ...] = ()
    flags: tuple[str, ...] = ()


# Data-driven Indian / Schedule III / Telecom rule pack with positive & negative test cases.
DEFAULT_RULE_PACK: tuple[MappingRule, ...] = (
    MappingRule(
        rule_id="IND-001",
        version="1.0",
        pattern=r"\bprovision for doubtful debts\b|\ballowance for doubtful\b",
        node_key="TRADE_RECEIVABLES_IMPAIRMENT",
        statement="BS",
        normal_balance="CREDIT",
        priority=10,
        positive_examples=("Provision for doubtful debts",),
        negative_examples=("Share capital", "Reserves and surplus"),
    ),
    MappingRule(
        rule_id="IND-002",
        version="1.0",
        pattern=r"\bcurrent maturities\b",
        node_key="CURRENT_BORROWINGS",
        statement="BS",
        normal_balance="CREDIT",
        priority=10,
        positive_examples=("Current maturities of long-term debt",),
        negative_examples=("Long-term borrowings",),
    ),
    MappingRule(
        rule_id="IND-003",
        version="1.0",
        pattern=r"\binput\s+(?:cgst|sgst|igst|gst)\b",
        node_key="OTHER_CURRENT_ASSETS",
        statement="BS",
        normal_balance="DEBIT",
        priority=15,
        positive_examples=("Input CGST receivable", "Input IGST"),
        negative_examples=("Output GST payable", "RCM payable"),
    ),
    MappingRule(
        rule_id="IND-004",
        version="1.0",
        pattern=r"\b(?:output\s+(?:cgst|sgst|igst|gst)|rcm\s+payable)\b",
        node_key="OTHER_CURRENT_LIABILITIES",
        statement="BS",
        normal_balance="CREDIT",
        priority=15,
        positive_examples=("Output GST payable", "RCM payable"),
        negative_examples=("Input CGST",),
    ),
    MappingRule(
        rule_id="IND-005",
        version="1.0",
        pattern=r"\btds\s+receivable\b|\badvance\s+tax\b|\bmat\s+credit\b",
        node_key="CURRENT_TAX_ASSETS",
        statement="BS",
        normal_balance="DEBIT",
        priority=15,
        positive_examples=("TDS receivable", "Advance tax", "MAT credit entitlement"),
        negative_examples=("TDS payable",),
    ),
    MappingRule(
        rule_id="IND-006",
        version="1.0",
        pattern=r"\btds\s+payable\b",
        node_key="OTHER_CURRENT_LIABILITIES",
        statement="BS",
        normal_balance="CREDIT",
        priority=15,
        positive_examples=("TDS payable",),
        negative_examples=("TDS receivable",),
    ),
    MappingRule(
        rule_id="IND-007",
        version="1.0",
        pattern=r"\bsuspense\b",
        node_key="SUSPENSE_ACCOUNT",
        statement="BS",
        normal_balance="DEBIT",
        priority=5,
        positive_examples=("Suspense account",),
        negative_examples=("Trade payables",),
    ),
    MappingRule(
        rule_id="IND-008",
        version="1.0",
        pattern=r"\bright of use\b|\brou\s+asset",
        node_key="ROU_ASSETS",
        statement="BS",
        normal_balance="DEBIT",
        priority=20,
        positive_examples=("Right of use assets", "RoU asset - tower"),
        negative_examples=("Lease liabilities",),
    ),
    MappingRule(
        rule_id="IND-009",
        version="1.0",
        pattern=r"(?<!non\s)(?<!non-)\bcurrent\s+lease\s+liabilit",
        node_key="CURRENT_LEASE_LIABILITIES",
        statement="BS",
        normal_balance="CREDIT",
        priority=18,
        positive_examples=("Current lease liabilities",),
        negative_examples=("Non-current lease liabilities",),
    ),
    MappingRule(
        rule_id="IND-010",
        version="1.0",
        pattern=r"\bnon\s+current\s+lease\s+liabilit|\blease\s+liabilit",
        node_key="NON_CURRENT_LEASE_LIABILITIES",
        statement="BS",
        normal_balance="CREDIT",
        priority=20,
        positive_examples=("Non-current lease liabilities",),
        negative_examples=("Right of use assets",),
    ),
    MappingRule(
        rule_id="TEL-001",
        version="1.0",
        pattern=(
            r"\bspectrum\b|\blicen[cs]e\s+fee\b"
            r"|\baccess\s+(?:and\s+)?interconnect|\bnetwork\s+operating\b"
        ),
        node_key="OPERATING_EXPENSES",
        statement="PL",
        normal_balance="DEBIT",
        priority=25,
        positive_examples=("Network operating expenses", "Access and interconnect charges"),
        negative_examples=("Share capital",),
    ),
)

# All 28 default Tally groups (15 primary + 13 sub) with parent chain & node_key target.
TALLY_28_DEFAULT_GROUPS: dict[str, tuple[str, str, StatementKind, NormalBalance]] = {
    # 15 Primary Groups
    "capital account": ("", "SHARE_CAPITAL", "BS", "CREDIT"),
    "loans (liability)": ("", "BORROWINGS", "BS", "CREDIT"),
    "current liabilities": ("", "OTHER_CURRENT_LIABILITIES", "BS", "CREDIT"),
    "fixed assets": ("", "PPE", "BS", "DEBIT"),
    "investments": ("", "NON_CURRENT_INVESTMENTS", "BS", "DEBIT"),
    "current assets": ("", "OTHER_CURRENT_ASSETS", "BS", "DEBIT"),
    "branch / divisions": ("", "BRANCH_DIVISIONS", "BS", "DEBIT"),
    "misc. expenses (asset)": ("", "OTHER_NON_CURRENT_ASSETS", "BS", "DEBIT"),
    "suspense a/c": ("", "SUSPENSE_ACCOUNT", "BS", "DEBIT"),
    "sales accounts": ("", "REVENUE_FROM_OPERATIONS", "PL", "CREDIT"),
    "purchase accounts": ("", "COST_OF_GOODS_SOLD", "PL", "DEBIT"),
    "direct incomes": ("", "REVENUE_FROM_OPERATIONS", "PL", "CREDIT"),
    "direct expenses": ("", "OPERATING_EXPENSES", "PL", "DEBIT"),
    "indirect incomes": ("", "OTHER_INCOME", "PL", "CREDIT"),
    "indirect expenses": ("", "OPERATING_EXPENSES", "PL", "DEBIT"),
    # 13 Sub-Groups
    "reserves & surplus": ("capital account", "RETAINED_EARNINGS", "BS", "CREDIT"),
    "bank od a/c": ("loans (liability)", "CURRENT_BORROWINGS", "BS", "CREDIT"),
    "secured loans": ("loans (liability)", "BORROWINGS", "BS", "CREDIT"),
    "unsecured loans": ("loans (liability)", "BORROWINGS", "BS", "CREDIT"),
    "duties & taxes": ("current liabilities", "CURRENT_TAX_LIABILITIES", "BS", "CREDIT"),
    "provisions": ("current liabilities", "PROVISIONS", "BS", "CREDIT"),
    "sundry creditors": ("current liabilities", "TRADE_PAYABLES", "BS", "CREDIT"),
    "stock-in-hand": ("current assets", "INVENTORIES", "BS", "DEBIT"),
    "deposits (asset)": ("current assets", "OTHER_CURRENT_ASSETS", "BS", "DEBIT"),
    "loans & advances (asset)": ("current assets", "OTHER_CURRENT_ASSETS", "BS", "DEBIT"),
    "sundry debtors": ("current assets", "TRADE_RECEIVABLES", "BS", "DEBIT"),
    "cash-in-hand": ("current assets", "CASH_AND_EQUIVALENTS", "BS", "DEBIT"),
    "bank accounts": ("current assets", "CASH_AND_EQUIVALENTS", "BS", "DEBIT"),
}


def resolve_tally_group_chain(
    group_name: str,
    custom_parents: Mapping[str, str] | None = None,
) -> tuple[str, StatementKind, NormalBalance] | None:
    """Walk custom group parent chain up to one of Tally's 28 default groups."""
    norm_map = {normalize_text(k): normalize_text(v) for k, v in (custom_parents or {}).items()}
    default_norm = {normalize_text(k): v for k, v in TALLY_28_DEFAULT_GROUPS.items()}
    seen: set[str] = set()
    curr = normalize_text(group_name)
    while curr and curr not in seen:
        seen.add(curr)
        if curr in default_norm:
            _parent, node_key, stmt, nb = default_norm[curr]
            return node_key, stmt, nb
        parent = norm_map.get(curr, "")
        curr = parent
    return None


def verify_rule_pack(rules: Sequence[MappingRule] = DEFAULT_RULE_PACK) -> list[str]:
    """Execute embedded positive & negative tests for every rule in ``rules``."""
    failures: list[str] = []
    for rule in rules:
        rx = re.compile(rule.pattern, re.IGNORECASE)
        for pos in rule.positive_examples:
            if not rx.search(normalize_text(pos)):
                failures.append(f"{rule.rule_id} failed positive example: {pos!r}")
        for neg in rule.negative_examples:
            if rx.search(normalize_text(neg)):
                failures.append(f"{rule.rule_id} matched negative example: {neg!r}")
    return failures


class MappingResolver:
    """Deterministic precedence resolver (entity override > alias > Tally > regex > XBRL)."""

    def __init__(
        self,
        *,
        entity_overrides: Mapping[str, MappingCandidate] | None = None,
        entity_aliases: Mapping[str, MappingCandidate] | None = None,
        global_aliases: Mapping[str, MappingCandidate] | None = None,
        custom_tally_parents: Mapping[str, str] | None = None,
        rules: Sequence[MappingRule] = DEFAULT_RULE_PACK,
        xbrl_approved_map: Mapping[str, MappingCandidate] | None = None,
    ) -> None:
        self._entity_overrides = {normalize_text(k): v for k, v in (entity_overrides or {}).items()}
        self._entity_aliases = {normalize_text(k): v for k, v in (entity_aliases or {}).items()}
        self._global_aliases = {normalize_text(k): v for k, v in (global_aliases or {}).items()}
        self._custom_tally_parents = custom_tally_parents or {}
        self._rules = sorted(rules, key=lambda r: r.priority)
        self._xbrl_map = {normalize_text(k): v for k, v in (xbrl_approved_map or {}).items()}

    def resolve(
        self,
        ledger_name: str,
        *,
        tally_group: str | None = None,
        signed_balance_minor: int | None = None,
        xbrl_concept: str | None = None,
    ) -> MappingProposal:
        norm = normalize_text(ledger_name)
        flags: list[str] = []

        # 1. Entity override (highest precedence).
        if norm in self._entity_overrides:
            cand = self._entity_overrides[norm]
            self._check_sign_and_suspense(cand, signed_balance_minor, flags)
            return MappingProposal(
                ledger_name=ledger_name,
                normalized_name=norm,
                status="MAPPED",
                chosen_node_key=cand.node_key,
                method="entity_override",
                matched_rule_id=cand.rule_id,
                confidence=cand.confidence,
                candidates=(cand,),
                flags=tuple(flags),
            )

        # 2. Entity alias & 3. Global alias.
        for label, table in (
            ("entity_alias", self._entity_aliases),
            ("global_alias", self._global_aliases),
        ):
            if norm in table:
                cand = table[norm]
                self._check_sign_and_suspense(cand, signed_balance_minor, flags)
                return MappingProposal(
                    ledger_name=ledger_name,
                    normalized_name=norm,
                    status="MAPPED",
                    chosen_node_key=cand.node_key,
                    method=label,
                    matched_rule_id=cand.rule_id,
                    confidence=cand.confidence,
                    candidates=(cand,),
                    flags=tuple(flags),
                )

        # Collect candidates from Tally group chain, keyword rules & approved XBRL map.
        cands: list[MappingCandidate] = []
        if tally_group:
            tg = resolve_tally_group_chain(tally_group, self._custom_tally_parents)
            if tg is not None:
                cands.append(
                    MappingCandidate(
                        node_key=tg[0],
                        method="tally_group_chain",
                        rule_id=f"TALLY:{normalize_text(tally_group)}",
                        statement=tg[1],
                        normal_balance=tg[2],
                        confidence=Decimal("0.88"),
                    )
                )

        for rule in self._rules:
            if re.search(rule.pattern, norm, re.IGNORECASE):
                cands.append(
                    MappingCandidate(
                        node_key=rule.node_key,
                        method="keyword_regex",
                        rule_id=rule.rule_id,
                        statement=rule.statement,
                        normal_balance=rule.normal_balance,
                        confidence=Decimal("0.92"),
                    )
                )

        if xbrl_concept:
            xnorm = normalize_text(xbrl_concept)
            if xnorm in self._xbrl_map:
                cands.append(self._xbrl_map[xnorm])

        if not cands:
            return MappingProposal(
                ledger_name=ledger_name,
                normalized_name=norm,
                status="UNMAPPED",
                chosen_node_key=None,
                method="none",
                matched_rule_id=None,
                confidence=Decimal("0.00"),
                candidates=(),
                flags=("TB-004",),
            )

        # Conflict rule: disagreeing statement (BS vs PL) or normal_balance -> REVIEW!
        statements = {c.statement for c in cands}
        normals = {c.normal_balance for c in cands}
        if len(statements) > 1 or len(normals) > 1:
            return MappingProposal(
                ledger_name=ledger_name,
                normalized_name=norm,
                status="REVIEW",
                chosen_node_key=None,
                method="conflict_review",
                matched_rule_id=None,
                confidence=Decimal("0.00"),
                candidates=tuple(cands),
                flags=("MAPPING_CONFLICT",),
            )

        # Prefer keyword rule over generic Tally parent when statements agree.
        best = sorted(
            cands,
            key=lambda c: (-c.confidence, c.rule_id),
        )[0]
        self._check_sign_and_suspense(best, signed_balance_minor, flags)
        # Non-zero suspense blocks final export (TB-005).
        status: MappingStatus = "REVIEW" if "TB-005" in flags else "MAPPED"
        return MappingProposal(
            ledger_name=ledger_name,
            normalized_name=norm,
            status=status,
            chosen_node_key=best.node_key,
            method=best.method,
            matched_rule_id=best.rule_id,
            confidence=best.confidence,
            candidates=tuple(cands),
            flags=tuple(flags),
        )

    @staticmethod
    def _check_sign_and_suspense(
        cand: MappingCandidate,
        signed_balance_minor: int | None,
        flags: list[str],
    ) -> None:
        if cand.node_key == "SUSPENSE_ACCOUNT" and (signed_balance_minor or 0) != 0:
            flags.append("TB-005")
        if signed_balance_minor is not None and signed_balance_minor != 0:
            # Contradictory sign raises TB-006 and is NEVER flipped!
            if cand.normal_balance == "DEBIT" and signed_balance_minor < 0:
                flags.append("TB-006")
            elif cand.normal_balance == "CREDIT" and signed_balance_minor > 0:
                flags.append("TB-006")
