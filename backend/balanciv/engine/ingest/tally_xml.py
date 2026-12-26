"""Parse TallyPrime Trial Balance XML export using stdlib ``xml.etree.ElementTree`` only.

Assumed XML structure (synthetic dummy, balanced Debit = Credit, INR)::

    <TrialBalance>
      <LedgerEntries>
        <LedgerEntry>
          <Code>1001</Code>
          <Name>Cash and Cash Equivalents</Name>
          <Type>Asset</Type>
          <Currency>INR</Currency>
          <Debit_FY25>1500000</Debit_FY25>
          <Credit_FY25>0</Credit_FY25>
          <Debit_FY26>2450000</Debit_FY26>
          <Credit_FY26>0</Credit_FY26>
        </LedgerEntry>
        ...
      </LedgerEntries>
    </TrialBalance>

Each ``<LedgerEntry>`` produces one ``LedgerRow`` per fiscal year present
(``period`` is ``"FY25"`` / ``"FY26"``).  Blank or missing element text becomes
``None`` with a ``MISSING_VALUE`` exception and unparseable text becomes ``None``
with an ``INVALID_VALUE`` exception — both handled by ``ledger_row_from_text``
in the model layer, so no parsing logic is duplicated here.  No ``float`` ever
touches an amount.

``SourceRef`` carries ``file_name`` and the 1-indexed ``row`` of the
``<LedgerEntry>`` for provenance.
"""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from balanciv.engine.ingest.common import build_ledger_row_from_texts
from balanciv.engine.model import Currency, LedgerRow, Scale, SourceRef

# Fiscal-year suffixes we read from the XML, mapped to the period label.
_FY_TAGS: tuple[tuple[str, str, str], ...] = (
    # (period, debit element tag, credit element tag)
    ("FY25", "Debit_FY25", "Credit_FY25"),
    ("FY26", "Debit_FY26", "Credit_FY26"),
)


def _get_element_text(element: ET.Element, tag: str) -> str:
    """Get the stripped text content of a child element (``""`` if missing)."""
    child = element.find(tag)
    if child is None:
        return ""
    return (child.text or "").strip()


def ingest_tally_xml(path: Path) -> tuple[list[LedgerRow], list]:
    """Ingest a TallyPrime Trial Balance XML export file.

    Returns ``(ledger_rows, exceptions)``.  Each ``<LedgerEntry>`` yields one
    ``LedgerRow`` per fiscal year with exact ``SourceRef(file_name, row=...)``
    provenance (1-indexed position of the ``<LedgerEntry>``).

    Raises ``ValueError`` if the expected ``<LedgerEntries>`` element is missing.
    """
    tree = ET.parse(str(path))
    root = tree.getroot()

    ledger_entries = root.find("LedgerEntries")
    if ledger_entries is None:
        raise ValueError(
            f"{path.name}: XML does not contain the expected <LedgerEntries> element."
        )

    file_name = path.name
    result_rows: list[LedgerRow] = []
    all_exceptions: list = []

    for row_idx, entry in enumerate(ledger_entries.findall("LedgerEntry"), start=1):
        code = _get_element_text(entry, "Code")
        name = _get_element_text(entry, "Name")
        currency_text = _get_element_text(entry, "Currency")

        try:
            currency = Currency[currency_text] if currency_text else Currency.INR
        except KeyError:
            currency = Currency.INR

        source_ref = SourceRef(file_name=file_name, row=row_idx)

        for period, debit_tag, credit_tag in _FY_TAGS:
            debit_text = _get_element_text(entry, debit_tag)
            credit_text = _get_element_text(entry, credit_tag)
            ledger_row = build_ledger_row_from_texts(
                account_code=code,
                account_name=name,
                period=period,
                debit_text=debit_text,
                credit_text=credit_text,
                source_ref=source_ref,
                currency=currency,
                scale=Scale.UNITS,
            )
            result_rows.append(ledger_row)
            all_exceptions.extend(ledger_row.exceptions)

    return result_rows, all_exceptions
