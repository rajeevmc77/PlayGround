"""The MCP server's own OAuth server: it issues its own tokens and signs users in through Google.
Everything lives in memory, and a client never receives a Google token."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    IdentityAssertionParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from directory_mcp.oauth.google import (
    GoogleGrant,
    GoogleOAuth,
    GoogleSignInError,
    GoogleUnreachable,
    is_domain_account,
)
from directory_mcp.oauth.store import (
    ACCESS_TOKEN_SECONDS,
    Session,
    SessionStore,
    new_secret,
)

SCOPE = "directory.read"
PENDING_SIGN_IN_SECONDS = 600
CODE_SECONDS = 300
GOOGLE_REFRESH_MARGIN_SECONDS = 60
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")


@dataclass(frozen=True)
class _PendingSignIn:
    client_id: str
    params: AuthorizationParams = field(repr=False)
    expires_at: float


@dataclass(frozen=True)
class _IssuedCode:
    code: AuthorizationCode = field(repr=False)
    grant: GoogleGrant

    @property
    def expires_at(self) -> float:
        return self.code.expires_at


class DirectoryOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    def __init__(self, google: GoogleOAuth, clock: Callable[[], float] = time.time):
        self._google = google
        self._clock = clock
        self._clients: dict[str, OAuthClientInformationFull] = {}
        self._pending: dict[str, _PendingSignIn] = {}
        self._codes: dict[str, _IssuedCode] = {}
        self._sessions = SessionStore(clock)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self._clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """Registration is open to anyone, so only a client on this machine may receive codes."""
        uris = client_info.redirect_uris
        if not uris or not all(_is_loopback(uri) for uri in uris):
            raise RegistrationError(
                "invalid_redirect_uri", "Every redirect URI must be http(s) on localhost."
            )
        if client_info.scope is None:
            client_info.scope = SCOPE
        self._clients[client_info.client_id] = client_info

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        self._purge_expired()
        state = new_secret()
        self._pending[state] = _PendingSignIn(
            client.client_id, params, self._clock() + PENDING_SIGN_IN_SECONDS
        )
        return self._google.authorize_url(state)

    async def complete_google_sign_in(
        self, state: str, code: str | None, error: str | None
    ) -> str | None:
        """Where to send the browser after Google's callback; None for an unknown or old state."""
        pending = self._pending.pop(state, None)
        if pending is None or self._is_past(pending.expires_at):
            return None
        outcome = await self._sign_in_outcome(pending, code, error)
        params = pending.params
        return construct_redirect_uri(str(params.redirect_uri), **outcome, state=params.state)

    async def _sign_in_outcome(
        self, pending: _PendingSignIn, code: str | None, error: str | None
    ) -> dict[str, str]:
        if error or not code:
            return {"error": "access_denied"}
        try:
            grant = await self._google.exchange_code(code)
        except GoogleUnreachable:
            return {"error": "temporarily_unavailable"}
        except GoogleSignInError:
            return {"error": "access_denied"}
        if not is_domain_account(grant):
            return {"error": "access_denied"}
        return {"code": self._issue_code(pending, grant)}

    def _issue_code(self, pending: _PendingSignIn, grant: GoogleGrant) -> str:
        self._purge_expired()
        params = pending.params
        code = AuthorizationCode(
            code=new_secret(),
            scopes=params.scopes or [SCOPE],
            expires_at=self._clock() + CODE_SECONDS,
            client_id=pending.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject=grant.email,
        )
        self._codes[code.code] = _IssuedCode(code, grant)
        return code.code

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        issued = self._live_code(client, authorization_code)
        return issued.code if issued else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        # No await between the check and the removal: a code buys tokens once.
        issued = self._live_code(client, authorization_code.code)
        if issued is None:
            raise TokenError("invalid_grant", "authorization code does not exist")
        del self._codes[issued.code.code]
        self._purge_expired()
        return _token_answer(self._sessions.open(issued.code, issued.grant))

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        session = self._sessions.with_refresh_token(refresh_token, client.client_id)
        return session.refresh if session else None

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        # No await between the check and the removal: a refresh token rotates once.
        session = self._sessions.with_refresh_token(refresh_token.token, client.client_id)
        if session is None:
            raise TokenError("invalid_grant", "refresh token does not exist")
        self._sessions.rotate(session, scopes)
        return _token_answer(session)

    async def load_access_token(self, token: str) -> AccessToken | None:
        session = self._sessions.with_access_token(token)
        return session.access if session else None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self._sessions.revoke(token.token)

    async def exchange_identity_assertion(
        self, client: OAuthClientInformationFull, params: IdentityAssertionParams
    ) -> OAuthToken:
        raise NotImplementedError

    async def google_access_token(self, mcp_access_token: str) -> str:
        """The Google access token behind an MCP one, renewed when it is about to expire."""
        session = self._sessions.with_access_token(mcp_access_token)
        if session is None:
            raise _signed_out()
        if not self._is_past(session.grant.expires_at - GOOGLE_REFRESH_MARGIN_SECONDS):
            return session.grant.access_token
        renewed = await self._google.refresh(session.grant)
        if not self._sessions.holds(session):
            raise _signed_out()  # revoked while Google was answering
        session.grant = renewed
        return renewed.access_token

    def _live_code(self, client: OAuthClientInformationFull, code: str) -> _IssuedCode | None:
        issued = self._codes.get(code)
        if issued is None or issued.code.client_id != client.client_id:
            return None
        return None if self._is_past(issued.expires_at) else issued

    def _purge_expired(self) -> None:
        for entries in (self._pending, self._codes):
            for key in [k for k, entry in entries.items() if self._is_past(entry.expires_at)]:
                del entries[key]
        self._sessions.purge_expired()

    def _is_past(self, moment: float) -> bool:
        return self._clock() >= moment


def _is_loopback(uri: AnyUrl) -> bool:
    return uri.scheme in ("http", "https") and uri.host in LOOPBACK_HOSTS


def _token_answer(session: Session) -> OAuthToken:
    return OAuthToken(
        access_token=session.access.token,
        expires_in=ACCESS_TOKEN_SECONDS,
        scope=" ".join(session.access.scopes),
        refresh_token=session.refresh.token,
    )


def _signed_out() -> GoogleSignInError:
    return GoogleSignInError("This sign-in has ended. Sign in again.")
