"""P11.3 Generic OAuth 2.0 Authorization Code + PKCE S256 client & Fernet token store."""

from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken

from balanciv.connectors.sdk import ConnectorError
from balanciv.kernel.ids import canonical_json


def generate_pkce_pair() -> tuple[str, str]:
    """Generate RFC 7636 PKCE ``(code_verifier, code_challenge_S256)``."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


@dataclass(frozen=True, slots=True)
class OAuthConfig:
    provider: str
    client_id: str
    authorize_url: str
    token_url: str
    revoke_url: str = ""
    redirect_uri: str = "http://127.0.0.1:8765/callback"
    scopes: tuple[str, ...] = ()
    consent_text: str = "Read-only accounting sync via Balanciv."


@dataclass(frozen=True, slots=True)
class OAuthToken:
    access_token: str
    refresh_token: str
    expires_at_iso: str
    scope: str
    revoked: bool = False

    def is_expired(self, *, now: datetime | None = None) -> bool:
        current = now or datetime.now(UTC)
        exp = datetime.fromisoformat(self.expires_at_iso)
        return current >= exp


class EncryptedTokenStore:
    """In-memory or pluggable encrypted store using Fernet (AEAD)."""

    def __init__(self, fernet_key: bytes | None = None) -> None:
        self._key = fernet_key or Fernet.generate_key()
        self._fernet = Fernet(self._key)
        self._records: dict[tuple[str, str], bytes] = {}

    def save(self, entity_id: str, provider: str, token: OAuthToken) -> None:
        raw = canonical_json(
            {
                "access_token": token.access_token,
                "refresh_token": token.refresh_token,
                "expires_at_iso": token.expires_at_iso,
                "scope": token.scope,
                "revoked": token.revoked,
            }
        ).encode("utf-8")
        self._records[(entity_id, provider)] = self._fernet.encrypt(raw)

    def load(self, entity_id: str, provider: str) -> OAuthToken | None:
        import json

        blob = self._records.get((entity_id, provider))
        if blob is None:
            return None
        try:
            data = json.loads(self._fernet.decrypt(blob).decode("utf-8"))
        except InvalidToken as exc:
            raise ConnectorError(
                "TOKEN_DECRYPT_FAILED",
                "Stored authorization token could not be decrypted. Please reconnect.",
                next_actions=("Reconnect account via OAuth",),
            ) from exc
        return OAuthToken(
            access_token=str(data["access_token"]),
            refresh_token=str(data["refresh_token"]),
            expires_at_iso=str(data["expires_at_iso"]),
            scope=str(data["scope"]),
            revoked=bool(data.get("revoked", False)),
        )

    def delete(self, entity_id: str, provider: str) -> None:
        self._records.pop((entity_id, provider), None)


class OAuthClient:
    """Generic PKCE OAuth 2.0 client with pluggable token-exchange callback."""

    def __init__(
        self,
        config: OAuthConfig,
        store: EncryptedTokenStore,
        *,
        exchange_fn: Callable[[dict[str, str]], dict[str, object]] | None = None,
        revoke_fn: Callable[[str], bool] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self._exchange_fn = exchange_fn
        self._revoke_fn = revoke_fn

    def build_authorize_url(self, *, state: str) -> tuple[str, str]:
        verifier, challenge = generate_pkce_pair()
        params = {
            "response_type": "code",
            "client_id": self.config.client_id,
            "redirect_uri": self.config.redirect_uri,
            "scope": " ".join(self.config.scopes),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"{self.config.authorize_url}?{urlencode(params)}", verifier

    def exchange_code(self, *, entity_id: str, code: str, code_verifier: str) -> OAuthToken:
        if self._exchange_fn is None:
            raise ConnectorError(
                "OAUTH_UNCONFIGURED", "OAuth token endpoint handler is not configured."
            )
        resp = self._exchange_fn(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.config.redirect_uri,
                "client_id": self.config.client_id,
                "code_verifier": code_verifier,
            }
        )
        token = self._parse_token(resp)
        self.store.save(entity_id, self.config.provider, token)
        return token

    def get_valid_access_token(self, entity_id: str, *, now: datetime | None = None) -> str:
        token = self.store.load(entity_id, self.config.provider)
        if token is None:
            raise ConnectorError(
                "OAUTH_NOT_CONNECTED",
                f"{self.config.provider} is not connected. Please authorize access.",
                next_actions=(f"Connect {self.config.provider}",),
            )
        if token.revoked:
            raise ConnectorError(
                "OAUTH_REVOKED",
                f"{self.config.provider} authorization was revoked. Please reconnect.",
                next_actions=(f"Reconnect {self.config.provider}",),
            )
        if not token.is_expired(now=now):
            return token.access_token
        if self._exchange_fn is None or not token.refresh_token:
            raise ConnectorError(
                "OAUTH_EXPIRED",
                f"{self.config.provider} session expired. Please reconnect.",
                next_actions=(f"Reconnect {self.config.provider}",),
            )
        try:
            resp = self._exchange_fn(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": token.refresh_token,
                    "client_id": self.config.client_id,
                }
            )
        except Exception as exc:
            raise ConnectorError(
                "OAUTH_REFRESH_FAILED",
                f"Could not refresh {self.config.provider} session. Please reconnect.",
                next_actions=(f"Reconnect {self.config.provider}",),
            ) from exc
        if "error" in resp:
            raise ConnectorError(
                "OAUTH_REFRESH_FAILED",
                f"{self.config.provider} refresh failed ({resp['error']}). Please reconnect.",
                next_actions=(f"Reconnect {self.config.provider}",),
            )
        refreshed = self._parse_token(resp, fallback_refresh=token.refresh_token)
        self.store.save(entity_id, self.config.provider, refreshed)
        return refreshed.access_token

    def revoke(self, entity_id: str) -> None:
        token = self.store.load(entity_id, self.config.provider)
        if token is None:
            return
        if self._revoke_fn is not None:
            self._revoke_fn(token.access_token)
        revoked = OAuthToken(
            access_token="",
            refresh_token="",
            expires_at_iso=token.expires_at_iso,
            scope=token.scope,
            revoked=True,
        )
        self.store.save(entity_id, self.config.provider, revoked)

    @staticmethod
    def _parse_token(resp: dict[str, object], *, fallback_refresh: str = "") -> OAuthToken:
        access = str(resp.get("access_token", ""))
        if not access:
            raise ConnectorError("OAUTH_INVALID_RESPONSE", "Token response missing access_token.")
        refresh = str(resp.get("refresh_token", fallback_refresh))
        raw_exp = resp.get("expires_in", 3600)
        ttl_s = (
            int(raw_exp)
            if isinstance(raw_exp, (int, str)) and str(raw_exp).lstrip("-").isdigit()
            else 3600
        )
        exp_iso = (datetime.now(UTC) + timedelta(seconds=ttl_s)).isoformat()
        return OAuthToken(
            access_token=access,
            refresh_token=refresh,
            expires_at_iso=exp_iso,
            scope=str(resp.get("scope", "")),
        )
