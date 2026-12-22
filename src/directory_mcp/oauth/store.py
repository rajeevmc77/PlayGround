"""The OAuth server's signed-in sessions, in memory only: MCP tokens and the Google grant
behind them. No method awaits, so each one is atomic."""

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field

from mcp.server.auth.provider import AccessToken, AuthorizationCode, RefreshToken

from directory_mcp.oauth.google import GoogleGrant

ACCESS_TOKEN_SECONDS = 3600
REFRESH_TOKEN_SECONDS = 30 * 24 * 3600


@dataclass(eq=False)
class Session:
    """One user's sign-in through one client; rotation replaces its tokens, not the session."""

    grant: GoogleGrant
    access: AccessToken = field(repr=False)
    refresh: RefreshToken = field(repr=False)


class SessionStore:
    def __init__(self, clock: Callable[[], float]):
        self._clock = clock
        self._by_access: dict[str, Session] = {}
        self._by_refresh: dict[str, Session] = {}

    def open(self, code: AuthorizationCode, grant: GoogleGrant) -> Session:
        owner = {
            "client_id": code.client_id,
            "scopes": code.scopes,
            "resource": code.resource,
            "subject": code.subject,
        }
        access = AccessToken(**owner, **self._fresh_token(ACCESS_TOKEN_SECONDS))
        refresh = RefreshToken(**owner, **self._fresh_token(REFRESH_TOKEN_SECONDS))
        session = Session(grant, access, refresh)
        self._index(session)
        return session

    def rotate(self, session: Session, scopes: list[str]) -> None:
        """Gives the session new tokens; the old ones stop working."""
        self.forget(session)
        session.access = session.access.model_copy(
            update={**self._fresh_token(ACCESS_TOKEN_SECONDS), "scopes": scopes}
        )
        session.refresh = session.refresh.model_copy(
            update=self._fresh_token(REFRESH_TOKEN_SECONDS)
        )
        self._index(session)

    def with_access_token(self, token: str) -> Session | None:
        session = self._by_access.get(token)
        if session is None or self._is_past(session.access.expires_at):
            return None
        return session

    def with_refresh_token(self, token: str, client_id: str) -> Session | None:
        session = self._by_refresh.get(token)
        if session is None or session.refresh.client_id != client_id:
            return None
        return None if self._is_past(session.refresh.expires_at) else session

    def holds(self, session: Session) -> bool:
        return self._by_refresh.get(session.refresh.token) is session

    def revoke(self, token: str) -> None:
        """Ends the session either of whose tokens this is, if there is one."""
        session = self._by_access.get(token) or self._by_refresh.get(token)
        if session:
            self.forget(session)

    def forget(self, session: Session) -> None:
        self._by_access.pop(session.access.token, None)
        self._by_refresh.pop(session.refresh.token, None)

    def purge_expired(self) -> None:
        for session in list(self._by_refresh.values()):
            if self._is_past(session.refresh.expires_at):
                self.forget(session)

    def _index(self, session: Session) -> None:
        self._by_access[session.access.token] = session
        self._by_refresh[session.refresh.token] = session

    def _fresh_token(self, lifetime: int) -> dict:
        return {"token": new_secret(), "expires_at": int(self._clock()) + lifetime}

    def _is_past(self, moment: float) -> bool:
        return self._clock() >= moment


def new_secret() -> str:
    return secrets.token_urlsafe(32)
