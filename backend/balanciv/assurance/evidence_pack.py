"""F9 Evidence pack export (signed manifest), restatement register & standards-change monitor."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from balanciv.kernel.ids import canonical_json, sha256_bytes


def build_evidence_pack(
    files: Mapping[str, bytes],
    *,
    private_key: Ed25519PrivateKey,
    rule_pack_version: str,
    engine_version: str,
) -> bytes:
    """Create one deterministic ZIP evidence pack with SHA-256 + Ed25519-signed manifest."""
    hashes = {name: sha256_bytes(files[name]) for name in sorted(files)}
    manifest_obj = {
        "rule_pack_version": rule_pack_version,
        "engine_version": engine_version,
        "files": hashes,
    }
    manifest_bytes = canonical_json(manifest_obj).encode("utf-8")
    sig_b64 = base64.b64encode(private_key.sign(manifest_bytes)).decode("ascii")
    pub_b64 = base64.b64encode(private_key.public_key().public_bytes_raw()).decode("ascii")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            zf.writestr(name, files[name])
        zf.writestr("manifest.json", manifest_bytes)
        zf.writestr(
            "manifest.sig", json.dumps({"signature_b64": sig_b64, "public_key_b64": pub_b64})
        )
    return buf.getvalue()


def verify_evidence_pack(
    zip_bytes: bytes, *, trusted_public_key_b64: str
) -> tuple[bool, list[str]]:
    """Verify Ed25519 signature and SHA-256 digest of every file inside an evidence pack."""
    errors: list[str] = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = set(zf.namelist())
        if "manifest.json" not in names or "manifest.sig" not in names:
            return False, ["Missing manifest.json or manifest.sig."]
        manifest_bytes = zf.read("manifest.json")
        sig_obj = json.loads(zf.read("manifest.sig").decode("utf-8"))
        if sig_obj.get("public_key_b64") != trusted_public_key_b64:
            return False, ["Untrusted public key."]
        try:
            pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(trusted_public_key_b64))
            pub.verify(base64.b64decode(sig_obj["signature_b64"]), manifest_bytes)
        except (InvalidSignature, ValueError):
            return False, ["Invalid manifest signature."]
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        expected_files: dict[str, str] = manifest.get("files", {})
        for fname, exp_hash in expected_files.items():
            if fname not in names:
                errors.append(f"MISSING_FILE:{fname}")
            elif sha256_bytes(zf.read(fname)) != exp_hash:
                errors.append(f"HASH_MISMATCH:{fname}")
    return (not errors), errors


@dataclass(frozen=True, slots=True)
class RestatementEntry:
    entry_id: str
    fy_label: str
    node_key: str
    prior_minor: int
    restated_minor: int
    reason: str
    approver: str


def validate_restatement_register(
    changed_comparatives: Mapping[tuple[str, str], tuple[int, int]],
    entries: Sequence[RestatementEntry],
) -> tuple[bool, list[str]]:
    covered = {
        (e.fy_label, e.node_key): e for e in entries if e.reason.strip() and e.approver.strip()
    }
    missing = [f"{fy}:{nk}" for (fy, nk) in sorted(changed_comparatives) if (fy, nk) not in covered]
    return (not missing), missing


def check_newer_pack_banner(
    *,
    doc_pack_version: str,
    period_start: date,
    available_packs: Sequence[tuple[str, date]],
) -> str | None:
    """Manual standards-change monitor: alert when a newer pack applies (never auto-downloads)."""
    applicable = sorted(
        [(ver, eff) for ver, eff in available_packs if eff <= period_start],
        key=lambda item: item[1],
    )
    if applicable and applicable[-1][0] != doc_pack_version:
        return f"Newer rule pack {applicable[-1][0]} applies to period {period_start.isoformat()}."
    return None
