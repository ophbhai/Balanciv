"""P11.4/P11.5/P11.6 Cloud ERP connectors: Zoho Books, QuickBooks Online, Xero.

NOTE [VERIFY]: Verify live REST endpoints, minor versions, tiers & scopes against
current Zoho Books, Intuit QuickBooks Online, and Xero API documentation before enabling.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from balanciv.connectors.sdk import ConnectorError, ConnectorManifest, PullRequest, RawEnvelope
from balanciv.kernel.ids import cell_id, evidence_id, sha256_bytes
from balanciv.kernel.money import D, q
from balanciv.kernel.schemas import Cell, TableBlock


def _rows_to_table_block(
    *,
    filename: str,
    envelope: RawEnvelope,
    rows: list[tuple[str, str, str]],
) -> TableBlock:
    ev_id = evidence_id(envelope.payload_sha256, envelope.data_kind, envelope.period_label)
    cells: list[Cell] = []
    headers = ("Account", "Debit", "Credit")
    for c_idx, h in enumerate(headers):
        cells.append(
            Cell(
                cell_id=cell_id(envelope.payload_sha256, envelope.data_kind, 0, c_idx),
                evidence_id=ev_id,
                row=0,
                col=c_idx,
                raw_text=h,
            )
        )
    for r_idx, (acct, dr, cr) in enumerate(rows, start=1):
        for c_idx, val in enumerate((acct, dr, cr)):
            cells.append(
                Cell(
                    cell_id=cell_id(envelope.payload_sha256, envelope.data_kind, r_idx, c_idx),
                    evidence_id=ev_id,
                    row=r_idx,
                    col=c_idx,
                    raw_text=val,
                )
            )
    return TableBlock(
        table_id=f"{envelope.connector_id}_{envelope.period_label}_{envelope.payload_sha256[:8]}",
        blob_sha256=envelope.payload_sha256,
        sheet_or_page=envelope.data_kind,
        headers=headers,
        cells=tuple(cells),
        source=filename,
        metadata=(
            ("connector_id", envelope.connector_id),
            ("payload_sha256", envelope.payload_sha256),
        ),
    )


def _derive_tb_from_journals(lines: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """Derive Dr/Cr balances deterministically using Decimal when TB report is absent."""
    dr_map: dict[str, Decimal] = {}
    cr_map: dict[str, Decimal] = {}
    for line in lines:
        acct = str(line.get("account_name") or line.get("account") or "").strip()
        if not acct:
            continue
        amt = q(D(str(line.get("amount", "0"))))
        side = str(line.get("side", "debit")).casefold()
        if side == "credit":
            cr_map[acct] = cr_map.get(acct, Decimal("0.00")) + amt
        else:
            dr_map[acct] = dr_map.get(acct, Decimal("0.00")) + amt
    rows: list[tuple[str, str, str]] = []
    for acct in sorted(set(dr_map) | set(cr_map)):
        net = dr_map.get(acct, Decimal("0.00")) - cr_map.get(acct, Decimal("0.00"))
        if net >= 0:
            rows.append((acct, format(q(net), "f"), "0.00"))
        else:
            rows.append((acct, "0.00", format(q(-net), "f")))
    return rows


class ZohoBooksConnector:
    """[VERIFY] Zoho Books org-scoped REST connector (OAuth, cloud consent gated)."""

    def __init__(
        self,
        *,
        base_url: str = "https://www.zohoapis.com/books/v3",
        access_token: str = "",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._access_token = access_token
        self._transport = transport
        self.manifest = ConnectorManifest(
            connector_id="zoho_books",
            display_name="Zoho Books",
            version="0.1-unverified",
            kind="cloud",
            host=httpx.URL(base_url).host or "www.zohoapis.com",
            rate_limit_per_min=60,
            required_scopes=("ZohoBooks.fullaccess.READ",),
        )

    def pull(self, request: PullRequest) -> RawEnvelope:
        org_id = request.entity.external_org_id
        if not org_id:
            raise ConnectorError("ZOHO_ORG_MISSING", "Zoho organization_id is required.")
        endpoint = (
            "/reports/trialbalance" if request.data_kind == "trial_balance" else "/chartofaccounts"
        )
        headers = (
            {"Authorization": f"Zoho-oauthtoken {self._access_token}"} if self._access_token else {}
        )
        with httpx.Client(
            base_url=self.base_url, transport=self._transport, timeout=20.0
        ) as client:
            resp = client.get(endpoint, params={"organization_id": org_id}, headers=headers)
        if resp.status_code == 429:
            raise ConnectorError("ZOHO_RATE_LIMIT", "Zoho API rate limit reached.", retryable=True)
        if resp.status_code >= 400:
            raise ConnectorError(
                "ZOHO_HTTP_ERROR",
                f"Zoho returned HTTP {resp.status_code}.",
                retryable=resp.status_code >= 500,
            )
        return RawEnvelope(
            connector_id=self.manifest.connector_id,
            entity_id=request.entity.entity_id,
            data_kind=request.data_kind,
            period_label=request.period_label,
            payload=resp.content,
            content_type="application/json",
            fetched_at=datetime.now(UTC).isoformat(),
            metadata={"organization_id": org_id},
        )


class ZohoBooksAdapter:
    def adapt(self, envelope: RawEnvelope) -> list[TableBlock]:
        try:
            data = json.loads(envelope.payload.decode("utf-8"))
        except Exception as exc:
            raise ConnectorError("ZOHO_MALFORMED_JSON", f"Malformed Zoho payload: {exc}") from exc
        if not isinstance(data, dict):
            raise ConnectorError("ZOHO_MALFORMED_JSON", "Expected JSON object from Zoho Books.")
        if "trial_balance" in data and isinstance(data["trial_balance"], list):
            rows = [
                (
                    str(r["account_name"]),
                    format(q(D(str(r.get("debit", "0")))), "f"),
                    format(q(D(str(r.get("credit", "0")))), "f"),
                )
                for r in data["trial_balance"]
            ]
        elif "journals" in data and isinstance(data["journals"], list):
            rows = _derive_tb_from_journals(data["journals"])
        else:
            raise ConnectorError("ZOHO_SCHEMA_ERROR", "Missing trial_balance or journals array.")
        return [_rows_to_table_block(filename="zoho_books.json", envelope=envelope, rows=rows)]


class QuickBooksConnector:
    """[VERIFY] Intuit QuickBooks Online REST connector (realm_id + minorversion)."""

    def __init__(
        self,
        *,
        base_url: str = "https://sandbox-quickbooks.api.intuit.com/v3",
        minor_version: str = "70",
        access_token: str = "",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.minor_version = minor_version
        self._access_token = access_token
        self._transport = transport
        self.manifest = ConnectorManifest(
            connector_id="quickbooks_online",
            display_name="QuickBooks Online",
            version="0.1-unverified",
            kind="cloud",
            host=httpx.URL(base_url).host or "sandbox-quickbooks.api.intuit.com",
            rate_limit_per_min=60,
            required_scopes=("com.intuit.quickbooks.accounting",),
        )

    def pull(self, request: PullRequest) -> RawEnvelope:
        realm_id = request.entity.external_org_id
        if not realm_id:
            raise ConnectorError("QBO_REALM_MISSING", "QuickBooks realm_id is required.")
        headers = {"Accept": "application/json"}
        if self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"
        with httpx.Client(
            base_url=self.base_url, transport=self._transport, timeout=20.0
        ) as client:
            resp = client.get(
                f"/company/{realm_id}/reports/TrialBalance",
                params={"minorversion": self.minor_version},
                headers=headers,
            )
        if resp.status_code == 429:
            raise ConnectorError("QBO_RATE_LIMIT", "QuickBooks rate limit reached.", retryable=True)
        if resp.status_code >= 400:
            raise ConnectorError(
                "QBO_HTTP_ERROR",
                f"QuickBooks returned HTTP {resp.status_code}.",
                retryable=resp.status_code >= 500,
            )
        return RawEnvelope(
            connector_id=self.manifest.connector_id,
            entity_id=request.entity.entity_id,
            data_kind=request.data_kind,
            period_label=request.period_label,
            payload=resp.content,
            content_type="application/json",
            fetched_at=datetime.now(UTC).isoformat(),
            metadata={"realm_id": realm_id, "minorversion": self.minor_version},
        )


class QuickBooksAdapter:
    def adapt(self, envelope: RawEnvelope) -> list[TableBlock]:
        try:
            data = json.loads(envelope.payload.decode("utf-8"))
        except Exception as exc:
            raise ConnectorError("QBO_MALFORMED_JSON", f"Malformed QBO payload: {exc}") from exc
        if not isinstance(data, dict) or "Rows" not in data:
            raise ConnectorError("QBO_SCHEMA_ERROR", "QBO response missing Rows object.")
        rows_raw = data["Rows"].get("Row", [])
        rows: list[tuple[str, str, str]] = []
        for item in rows_raw:
            cols = item.get("ColData", [])
            if len(cols) >= 3:
                rows.append(
                    (
                        str(cols[0].get("value", "")),
                        format(q(D(str(cols[1].get("value") or "0"))), "f"),
                        format(q(D(str(cols[2].get("value") or "0"))), "f"),
                    )
                )
        return [_rows_to_table_block(filename="quickbooks.json", envelope=envelope, rows=rows)]


class XeroConnector:
    """[VERIFY] Xero accounting API connector (tenant header + offset journal pagination)."""

    def __init__(
        self,
        *,
        base_url: str = "https://api.xero.com/api.xro/2.0",
        access_token: str = "",
        page_size: int = 100,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._access_token = access_token
        self.page_size = page_size
        self._transport = transport
        self.manifest = ConnectorManifest(
            connector_id="xero",
            display_name="Xero",
            version="0.1-unverified",
            kind="cloud",
            host=httpx.URL(base_url).host or "api.xero.com",
            rate_limit_per_min=60,
            required_scopes=("accounting.reports.read", "accounting.journals.read"),
        )

    def pull(self, request: PullRequest) -> RawEnvelope:
        tenant_id = request.entity.external_org_id
        if not tenant_id:
            raise ConnectorError("XERO_TENANT_MISSING", "Xero tenant ID is required.")
        headers = {"Accept": "application/json", "Xero-Tenant-Id": tenant_id}
        if self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"

        with httpx.Client(
            base_url=self.base_url, transport=self._transport, timeout=20.0
        ) as client:
            if request.data_kind == "journals":
                offset = 0
                all_journals: list[dict[str, Any]] = []
                while True:
                    resp = client.get("/Journals", params={"offset": offset}, headers=headers)
                    if resp.status_code == 429:
                        raise ConnectorError(
                            "XERO_RATE_LIMIT", "Xero rate limit reached.", retryable=True
                        )
                    if resp.status_code >= 400:
                        raise ConnectorError(
                            "XERO_HTTP_ERROR", f"Xero returned HTTP {resp.status_code}."
                        )
                    batch = resp.json().get("Journals", [])
                    all_journals.extend(batch)
                    if len(batch) < self.page_size:
                        break
                    offset = int(batch[-1].get("JournalNumber", offset + len(batch)))
                raw = json.dumps({"Journals": all_journals}, sort_keys=True).encode("utf-8")
            else:
                resp = client.get("/Reports/TrialBalance", headers=headers)
                if resp.status_code == 429:
                    raise ConnectorError(
                        "XERO_RATE_LIMIT", "Xero rate limit reached.", retryable=True
                    )
                if resp.status_code >= 400:
                    raise ConnectorError(
                        "XERO_HTTP_ERROR", f"Xero returned HTTP {resp.status_code}."
                    )
                raw = resp.content
        return RawEnvelope(
            connector_id=self.manifest.connector_id,
            entity_id=request.entity.entity_id,
            data_kind=request.data_kind,
            period_label=request.period_label,
            payload=raw,
            content_type="application/json",
            fetched_at=datetime.now(UTC).isoformat(),
            metadata={"tenant_id": tenant_id, "sha256": sha256_bytes(raw)},
        )


class XeroAdapter:
    def adapt(self, envelope: RawEnvelope) -> list[TableBlock]:
        try:
            data = json.loads(envelope.payload.decode("utf-8"))
        except Exception as exc:
            raise ConnectorError("XERO_MALFORMED_JSON", f"Malformed Xero payload: {exc}") from exc
        if not isinstance(data, dict):
            raise ConnectorError("XERO_MALFORMED_JSON", "Expected JSON object from Xero.")
        if "Reports" in data and isinstance(data["Reports"], list) and data["Reports"]:
            rows: list[tuple[str, str, str]] = []
            for section in data["Reports"][0].get("Rows", []):
                for r in section.get("Rows", []):
                    cells = r.get("Cells", [])
                    if len(cells) >= 3:
                        rows.append(
                            (
                                str(cells[0].get("Value", "")),
                                format(q(D(str(cells[1].get("Value") or "0"))), "f"),
                                format(q(D(str(cells[2].get("Value") or "0"))), "f"),
                            )
                        )
            return [_rows_to_table_block(filename="xero.json", envelope=envelope, rows=rows)]
        if "Journals" in data and isinstance(data["Journals"], list):
            lines: list[dict[str, Any]] = []
            for j in data["Journals"]:
                for jl in j.get("JournalLines", []):
                    amt = D(str(jl.get("NetAmount", "0")))
                    lines.append(
                        {
                            "account": jl.get("AccountName", ""),
                            "amount": format(abs(amt), "f"),
                            "side": "debit" if amt >= 0 else "credit",
                        }
                    )
            return [
                _rows_to_table_block(
                    filename="xero_journals.json",
                    envelope=envelope,
                    rows=_derive_tb_from_journals(lines),
                )
            ]
        raise ConnectorError("XERO_SCHEMA_ERROR", "Missing Reports or Journals payload.")
