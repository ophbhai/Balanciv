"""P11.2 Tally Prime XML gateway connector (async httpx + hardened R06/SEC-001 parser)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from xml.sax.saxutils import escape as xml_escape

import httpx

from balanciv.connectors.sdk import ConnectorError, ConnectorManifest, PullRequest, RawEnvelope
from balanciv.extractors.tally_xml_adapter import (
    TallySecurityError,
    decode_tally,
    extract_tally_xml,
    safe_parse,
)
from balanciv.kernel.schemas import TableBlock

# Versioned TDL templates [VERIFY] exact TDL report/field names against customer Tally version.
TDL_TEMPLATE_VERSION = "tally_prime_v1_unverified"
TDL_TEMPLATES: dict[str, str] = {
    "companies": (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>"
        "<TYPE>Collection</TYPE><ID>List of Companies</ID></HEADER>"
        "<BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
        "</STATICVARIABLES></DESC></BODY></ENVELOPE>"
    ),
    "groups": (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>"
        "<TYPE>Collection</TYPE><ID>List of Groups</ID></HEADER>"
        "<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY>"
        "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES></DESC></BODY></ENVELOPE>"
    ),
    "ledgers": (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>"
        "<TYPE>Collection</TYPE><ID>List of Ledgers</ID></HEADER>"
        "<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY>"
        "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES></DESC></BODY></ENVELOPE>"
    ),
    "trial_balance": (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>"
        "<TYPE>Data</TYPE><ID>Trial Balance</ID></HEADER>"
        "<BODY><DESC><STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY>"
        "<SVFROMDATE>{from_date}</SVFROMDATE><SVTODATE>{to_date}</SVTODATE>"
        "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES></DESC></BODY></ENVELOPE>"
    ),
}


def build_tally_request_xml(
    template_name: str,
    *,
    company: str = "",
    from_date: str = "",
    to_date: str = "",
) -> str:
    """Build an XML-escaped Tally TDL request envelope."""
    if template_name not in TDL_TEMPLATES:
        raise ValueError(f"Unknown Tally TDL template: {template_name!r}")
    return TDL_TEMPLATES[template_name].format(
        company=xml_escape(company, {'"': "&quot;", "'": "&apos;"}),
        from_date=xml_escape(from_date),
        to_date=xml_escape(to_date),
    )


def date_slices_fy(from_yyyymmdd: str, to_yyyymmdd: str) -> list[tuple[str, str]]:
    """Split a range into smaller half/quarter chunks for partial-XML retry."""
    if len(from_yyyymmdd) != 8 or len(to_yyyymmdd) != 8:
        return [(from_yyyymmdd, to_yyyymmdd)]
    start = datetime.strptime(from_yyyymmdd, "%Y%m%d").date()
    end = datetime.strptime(to_yyyymmdd, "%Y%m%d").date()
    if end <= start:
        return [(from_yyyymmdd, to_yyyymmdd)]
    mid_ord = start.toordinal() + (end.toordinal() - start.toordinal()) // 2
    mid = datetime.fromordinal(mid_ord).date()
    nxt = datetime.fromordinal(mid_ord + 1).date()
    return [
        (start.strftime("%Y%m%d"), mid.strftime("%Y%m%d")),
        (nxt.strftime("%Y%m%d"), end.strftime("%Y%m%d")),
    ]


@dataclass(frozen=True, slots=True)
class TallyGatewayConfig:
    base_url: str = "http://127.0.0.1:9000"
    timeout_s: float = 30.0
    template_version: str = TDL_TEMPLATE_VERSION


class TallyGatewayConnector:
    """Async httpx client to Tally Prime XML gateway with hardened parsing."""

    def __init__(
        self,
        config: TallyGatewayConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config or TallyGatewayConfig()
        host = httpx.URL(self.config.base_url).host or "127.0.0.1"
        self.manifest = ConnectorManifest(
            connector_id="tally_prime",
            display_name="Tally Prime XML Gateway",
            version=self.config.template_version,
            kind="local",
            host=host,
            rate_limit_per_min=30,
        )
        self._transport = transport

    async def fetch_async(self, request: PullRequest) -> RawEnvelope:
        template_name = request.data_kind if request.data_kind in TDL_TEMPLATES else "trial_balance"
        body = build_tally_request_xml(
            template_name,
            company=request.params.get("company", request.entity.display_name),
            from_date=request.params.get("from_date", ""),
            to_date=request.params.get("to_date", ""),
        )
        try:
            async with httpx.AsyncClient(
                base_url=self.config.base_url,
                timeout=self.config.timeout_s,
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    "/", content=body.encode("utf-8"), headers={"Content-Type": "text/xml"}
                )
        except httpx.ConnectError as exc:
            raise ConnectorError(
                "TALLY_OFFLINE",
                "Cannot reach Tally Prime XML Gateway. "
                "Ensure Tally is open with XML enabled, or import XML manually.",
                retryable=False,
                next_actions=(
                    "Start Tally Prime and enable XML port",
                    "Use manual XML file import",
                ),
            ) from exc
        except httpx.TimeoutException as exc:
            raise ConnectorError(
                "TALLY_TIMEOUT",
                "Tally Prime gateway timed out; try pulling a smaller date slice.",
                retryable=True,
                next_actions=("Retry with quarterly/monthly date slice",),
            ) from exc

        payload = resp.content
        if not payload or not payload.strip():
            raise ConnectorError(
                "TALLY_PARTIAL",
                "Tally returned an empty or partial XML response; retry with a smaller date slice.",
                retryable=True,
                next_actions=("Retry with smaller date slice",),
            )

        # Detect malformed/truncated XML early.
        if b"<ENVELOPE" not in payload.upper() and b"</" not in payload:
            # Handle UTF-16 BOM before checking tag presence.
            decoded_bytes, _meta = decode_tally(payload)
            if b"<ENVELOPE" not in decoded_bytes.upper():
                raise ConnectorError(
                    "TALLY_PARTIAL",
                    "Tally response appears truncated or non-XML.",
                    retryable=True,
                    next_actions=("Retry with smaller date slice", "Route raw file to Grid Rescue"),
                )
        return RawEnvelope(
            connector_id=self.manifest.connector_id,
            entity_id=request.entity.entity_id,
            data_kind=request.data_kind,
            period_label=request.period_label,
            payload=payload,
            content_type="application/xml",
            fetched_at=datetime.now(UTC).isoformat(),
            metadata={
                "template_version": self.config.template_version,
                "status_code": resp.status_code,
            },
        )

    def pull(self, request: PullRequest) -> RawEnvelope:
        import asyncio

        return asyncio.run(self.fetch_async(request))


class TallyXmlAdapter:
    """Adapts Tally XML envelopes into ``TableBlock[]`` using R06 + SEC-001 hardening."""

    def adapt(self, envelope: RawEnvelope) -> list[TableBlock]:
        if not envelope.payload or not envelope.payload.strip():
            raise ConnectorError("TALLY_PARTIAL", "Empty Tally XML envelope.", retryable=True)
        try:
            # Enforce XXE / DTD / entity-expansion blocking first.
            safe_parse(envelope.payload)
        except TallySecurityError as exc:
            raise ConnectorError(
                "SEC-001_XML_BLOCKED",
                str(exc),
                retryable=False,
                next_actions=("Remove DOCTYPE/ENTITY declarations from XML file",),
            ) from exc
        except Exception as exc:
            raise ConnectorError(
                "TALLY_PARSE_ERROR",
                f"Malformed Tally XML: {exc}. Route raw file to Grid Rescue.",
                retryable=False,
                next_actions=("Inspect raw XML in Grid Rescue Editor",),
            ) from exc

        res = extract_tally_xml(
            envelope.payload,
            filename=f"{envelope.entity_id}_{envelope.period_label}.xml",
        )
        error_warnings = [
            w for w in res.warnings if w.get("code") in {"ERR-004", "ERR-005", "SEC-001"}
        ]
        if error_warnings:
            raise ConnectorError(
                "TALLY_EXTRACT_ERROR",
                str(error_warnings[0].get("message", "Extract error.")),
            )
        return list(res.tables)
