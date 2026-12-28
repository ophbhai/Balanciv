"""P15.6 Signed plugin marketplace, sandbox boundary, white-label branding & client portal."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from balanciv.kernel.ids import canonical_json


@dataclass(frozen=True, slots=True)
class PluginManifest:
    plugin_id: str
    version: str
    licence: str
    permissions: tuple[str, ...]
    signature_b64: str
    public_key_b64: str

    def signing_payload(self) -> bytes:
        return canonical_json(
            {
                "plugin_id": self.plugin_id,
                "version": self.version,
                "licence": self.licence,
                "permissions": list(self.permissions),
            }
        ).encode("utf-8")


def sign_plugin_manifest(
    *,
    plugin_id: str,
    version: str,
    licence: str,
    permissions: tuple[str, ...],
    private_key: Ed25519PrivateKey,
) -> PluginManifest:
    payload = canonical_json(
        {
            "plugin_id": plugin_id,
            "version": version,
            "licence": licence,
            "permissions": list(permissions),
        }
    ).encode("utf-8")
    sig = base64.b64encode(private_key.sign(payload)).decode("ascii")
    pub = base64.b64encode(private_key.public_key().public_bytes_raw()).decode("ascii")
    return PluginManifest(plugin_id, version, licence, permissions, sig, pub)


def verify_plugin_manifest(
    manifest: PluginManifest,
    trusted_public_key_b64: str,
) -> bool:
    """Reject unsigned, tampered, or untrusted-key plugin manifests."""
    if not manifest.signature_b64 or manifest.public_key_b64 != trusted_public_key_b64:
        return False
    try:
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(trusted_public_key_b64))
        pub.verify(base64.b64decode(manifest.signature_b64), manifest.signing_payload())
        return True
    except (InvalidSignature, ValueError):
        return False


def validate_plugin_sandbox(
    manifest: PluginManifest,
    *,
    plugin_root: Path,
    requested_path: Path,
) -> None:
    """Enforce no posting writes and no filesystem access outside plugin folder."""
    if any(p.lower() in {"write_postings", "posting:write", "admin"} for p in manifest.permissions):
        raise PermissionError(
            f"Plugin {manifest.plugin_id!r} requests forbidden posting-write permission."
        )
    root = plugin_root.resolve()
    target = requested_path.resolve()
    if root != target and root not in target.parents:
        raise PermissionError(f"Plugin {manifest.plugin_id!r} attempted escape outside {root}.")


@dataclass(frozen=True, slots=True)
class WhiteLabelBranding:
    firm_name: str
    primary_color_hex: str
    header_text: str
    logo_path: str = ""


def client_portal_can_access(
    *,
    user_role: str,
    user_entities: frozenset[str],
    target_entity: str,
    action: str,
) -> bool:
    """Read-only client portal access strictly scoped per entity."""
    if action != "read":
        return False
    if user_role not in {"client_read_only", "read_only"}:
        return False
    return target_entity in user_entities
