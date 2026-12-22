"""The MCP server: directory tools for Claude behind this server's own OAuth sign-in."""

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response

from directory_mcp.directory_api import (
    AppTooSlow,
    AppUnreachable,
    DirectoryApi,
    DirectoryRefused,
    GoogleSignInExpired,
)
from directory_mcp.domain.users import find_by_email, search_users
from directory_mcp.oauth.google import GoogleSignInError, GoogleUnreachable
from directory_mcp.oauth.provider import SCOPE, DirectoryOAuthProvider

MCP_PATH = "/mcp"
GOOGLE_CALLBACK_PATH = "/oauth/google/callback"
UNKNOWN_SIGN_IN = "Unknown or expired sign-in. Start again from Claude."
# Errors whose own text tells the user what happened.
_EXPLAINED_ERRORS = (
    GoogleUnreachable,
    GoogleSignInExpired,
    AppUnreachable,
    AppTooSlow,
    DirectoryRefused,
)


def build_server(
    provider: DirectoryOAuthProvider, directory: DirectoryApi, public_url: str
) -> MCPServer:
    """`public_url` has no path and no trailing slash: clients compare it as the issuer."""
    server = MCPServer(
        "aot-directory", auth=_auth_settings(public_url), auth_server_provider=provider
    )
    _add_google_callback(server, provider)
    tools = _DirectoryTools(provider, directory)
    server.add_tool(tools.list_directory_users)
    server.add_tool(tools.search_directory_users)
    server.add_tool(tools.get_directory_user)
    return server


def build_app(server: MCPServer, public_url: str) -> Starlette:
    """The server's ASGI app; its MCP endpoint answers only to `public_url`'s host and origin."""
    return server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[urlsplit(public_url).netloc],
            allowed_origins=[public_url],
        ),
    )


def _auth_settings(public_url: str) -> AuthSettings:
    return AuthSettings(
        issuer_url=public_url,
        resource_server_url=f"{public_url}{MCP_PATH}",
        required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE]),
        revocation_options=RevocationOptions(enabled=True),
        # The only tokens accepted are those in this server's own store, issued by it for itself.
        validate_token_resource=False,
    )


def _add_google_callback(server: MCPServer, provider: DirectoryOAuthProvider) -> None:
    @server.custom_route(GOOGLE_CALLBACK_PATH, methods=["GET"])
    async def google_callback(request: Request) -> Response:
        query = request.query_params
        client_url = await provider.complete_google_sign_in(
            query.get("state", ""), query.get("code"), query.get("error")
        )
        headers = {"Cache-Control": "no-store"}
        if client_url is None:
            return PlainTextResponse(UNKNOWN_SIGN_IN, status_code=400, headers=headers)
        return RedirectResponse(client_url, status_code=302, headers=headers)


class _DirectoryTools:
    """The tools. Claude reads their docstrings to choose one."""

    def __init__(self, provider: DirectoryOAuthProvider, directory: DirectoryApi):
        self._provider = provider
        self._directory = directory

    async def list_directory_users(self, active_only: bool = False) -> dict[str, Any]:
        """List every user in the aot-technologies.com company directory.

        Returns {source, active_only, count, users}: `source` is the Google API that listed the
        users, `count` how many there are, and each user has a name, emails, addresses and a
        photo link.
        active_only=True keeps only accounts that are neither suspended nor archived.
        To find particular people, use search_directory_users: this list can be long.
        """
        answer = await self._fetch(active_only)
        return _listing(answer, answer["users"])

    async def search_directory_users(
        self, query: str, active_only: bool = False, limit: int = 50
    ) -> dict[str, Any]:
        """Find users in the aot-technologies.com company directory by part of a name, an email
        or an address, ignoring case.

        Returns {source, active_only, count, users}: `users` holds the first `limit` matches and
        `count` how many are returned, so a count equal to `limit` may mean there are more.
        active_only=True keeps only accounts that are neither suspended nor archived.
        """
        _check_search(query, limit)
        answer = await self._fetch(active_only)
        return _listing(answer, search_users(answer["users"], query, limit))

    async def get_directory_user(self, email: str, active_only: bool = False) -> dict[str, Any]:
        """Look up one user of the aot-technologies.com company directory by exact email address.

        Returns that user's name, emails, addresses and photo link, or an error when
        nobody has the email.
        active_only=True keeps only accounts that are neither suspended nor archived, so a
        suspended user is then reported as not found.
        """
        answer = await self._fetch(active_only)
        user = find_by_email(answer["users"], email)
        if user is None:
            raise ToolError(f"No directory user with email {email}")
        return dict(user)

    async def _fetch(self, active_only: bool) -> dict:
        """The app's answer for the signed-in user. Errors are not chained, so that no detail
        beyond their own text can reach a log."""
        try:
            return await self._directory.users(await self._google_token(), active_only)
        except _EXPLAINED_ERRORS as error:
            raise ToolError(str(error)) from None
        except GoogleSignInError:
            raise ToolError(str(GoogleSignInExpired())) from None

    async def _google_token(self) -> str:
        access = get_access_token()
        if access is None:
            raise GoogleSignInExpired()
        return await self._provider.google_access_token(access.token)


def _check_search(query: str, limit: int) -> None:
    """Refuses bad arguments before any request is made, by the domain's own rules."""
    try:
        search_users([], query, limit)
    except ValueError as error:
        raise ToolError(str(error)) from None


def _listing(answer: Mapping, users: Sequence[Mapping]) -> dict[str, Any]:
    return {
        "source": answer["source"],
        "active_only": answer["active_only"],
        "count": len(users),
        "users": users,
    }
