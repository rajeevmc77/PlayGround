"""Google sign-in, the OAuth server's only contact with Google; error texts are shown to users
and never carry a token, code, secret or Google's answer."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlencode

import httpx
from google.auth import jwt

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DOMAIN = "aot-technologies.com"
SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/directory.readonly",
    "https://www.googleapis.com/auth/admin.directory.user.readonly",
)


class GoogleSignInError(Exception):
    pass


class GoogleUnreachable(GoogleSignInError):
    def __init__(self):
        super().__init__("Could not reach Google. Try again in a moment.")


@dataclass(frozen=True)
class GoogleGrant:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: float
    email: str
    hosted_domain: str


def is_domain_account(grant: GoogleGrant) -> bool:
    """Whether Google says the account belongs to the company's Workspace and its domain."""
    return grant.hosted_domain.lower() == DOMAIN and grant.email.lower().endswith(f"@{DOMAIN}")


def load_google_client(path: Path) -> tuple[str, str]:
    """(client id, client secret) of the Web-application client in `path`."""
    web = json.loads(path.read_text())["web"]
    return web["client_id"], web["client_secret"]


class GoogleOAuth:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        http: httpx.AsyncClient,
        clock: Callable[[], float] = time.time,
    ):
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._http = http
        self._clock = clock

    def authorize_url(self, state: str) -> str:
        query = {
            "response_type": "code",
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "state": state,
            "scope": " ".join(SCOPES),
            "hd": DOMAIN,
            "access_type": "offline",
            "prompt": "consent",
        }
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    async def exchange_code(self, code: str) -> GoogleGrant:
        answer = await self._request_tokens(
            grant_type="authorization_code", code=code, redirect_uri=self._redirect_uri
        )
        claims = self._checked_claims(answer.get("id_token"))
        hosted_domain = claims.get("hd")
        return GoogleGrant(
            access_token=answer["access_token"],
            refresh_token=answer.get("refresh_token"),
            expires_at=self._expiry(answer),
            email=claims["email"],
            hosted_domain=hosted_domain if isinstance(hosted_domain, str) else "",
        )

    async def refresh(self, grant: GoogleGrant) -> GoogleGrant:
        if not grant.refresh_token:
            raise GoogleSignInError("Google gave no way to renew this sign-in. Sign in again.")
        answer = await self._request_tokens(
            grant_type="refresh_token", refresh_token=grant.refresh_token
        )
        return replace(
            grant,
            access_token=answer["access_token"],
            refresh_token=answer.get("refresh_token") or grant.refresh_token,
            expires_at=self._expiry(answer),
        )

    async def _request_tokens(self, **form: str) -> dict:
        """Google's token answer, holding a usable access_token and expires_in."""
        response = await self._post_token_form(
            {**form, "client_id": self._client_id, "client_secret": self._client_secret}
        )
        if response.is_server_error:
            raise GoogleUnreachable()
        if response.status_code != 200:
            raise GoogleSignInError("Google refused the sign-in. Sign in again.")
        return _usable_answer(response)

    async def _post_token_form(self, form: dict) -> httpx.Response:
        try:
            return await self._http.post(TOKEN_URL, data=form)
        except httpx.TransportError:
            # Not chained: a protocol error can quote what was sent.
            raise GoogleUnreachable() from None

    def _checked_claims(self, id_token: object) -> dict:
        """The id_token's claims. Its signature is not verified: it came straight from Google's
        token endpoint over TLS (OIDC core 3.1.3.7)."""
        claims = _decoded_claims(id_token)
        if claims.get("aud") != self._client_id:
            raise GoogleSignInError("Google's sign-in was not issued to this server.")
        email = claims.get("email")
        if not isinstance(email, str) or not email or claims.get("email_verified") is not True:
            raise GoogleSignInError("Google did not confirm an email address for this account.")
        return claims

    def _expiry(self, answer: dict) -> float:
        return self._clock() + answer["expires_in"]


def _usable_answer(response: httpx.Response) -> dict:
    try:
        answer = response.json()
    except ValueError:
        raise _unusable() from None
    if not _holds_access_token(answer):
        raise _unusable()
    return answer


def _holds_access_token(answer: object) -> bool:
    if not isinstance(answer, dict) or not isinstance(answer.get("expires_in"), (int, float)):
        return False
    access_token = answer.get("access_token")
    return isinstance(access_token, str) and bool(access_token)


def _decoded_claims(id_token: object) -> dict:
    if not isinstance(id_token, str):
        raise _unusable()
    try:
        return jwt.decode(id_token, verify=False)
    except ValueError:
        # Not chained: the decoder quotes the token.
        raise _unusable() from None


def _unusable() -> GoogleSignInError:
    return GoogleSignInError("Google's sign-in answer could not be used. Sign in again.")
