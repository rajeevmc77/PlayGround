"""Async client for the web app's GET /api/users; each exception's text is shown to the user."""

import httpx


class AppUnreachable(Exception):
    def __init__(self, base_url: str):
        super().__init__(
            f"The web app is not reachable at {base_url}. Start it with: source start.sh"
        )


class AppTooSlow(Exception):
    def __init__(self, base_url: str):
        super().__init__(f"The web app at {base_url} took too long to answer. Try again.")


class GoogleSignInExpired(Exception):
    def __init__(self):
        super().__init__(
            "Your Google sign-in has expired or was revoked. "
            "Reconnect aot-directory from Claude's /mcp menu."
        )


class DirectoryRefused(Exception):
    pass


class DirectoryApi:
    def __init__(self, base_url: str, client: httpx.AsyncClient):
        self._base_url = base_url.rstrip("/")
        self._client = client

    async def users(self, google_token: str, active_only: bool) -> dict:
        response = await self._get_users(google_token, active_only)
        if response.status_code == 401:
            raise GoogleSignInExpired()
        if response.status_code == 403:
            raise _refusal(response)
        if response.status_code != 200:
            raise _unexpected(response)
        return _user_list(response)

    async def _get_users(self, google_token: str, active_only: bool) -> httpx.Response:
        try:
            return await self._client.get(
                f"{self._base_url}/api/users",
                params={"active_only": "true"} if active_only else None,
                headers={"Authorization": f"Bearer {google_token}"},
            )
        except httpx.ReadTimeout:
            raise AppTooSlow(self._base_url) from None
        except httpx.TransportError:
            # Not chained: a protocol error can quote the Authorization header.
            raise AppUnreachable(self._base_url) from None


def _user_list(response: httpx.Response) -> dict:
    """A 200 body holding what the tools read from it; none of a wrong one is quoted."""
    body = _json_object(response)
    if not ({"source", "active_only"} <= body.keys() and isinstance(body.get("users"), list)):
        raise DirectoryRefused(
            "The web app's answer was not a user list. Check that APP_BASE_URL points to it."
        )
    return body


def _refusal(response: httpx.Response) -> DirectoryRefused:
    body = _json_object(response)
    if "detail" not in body:
        return _unexpected(response)
    keys = ("people_api_error", "admin_sdk_error")
    reasons = "".join(f" ({body[key]})" for key in keys if key in body)
    return DirectoryRefused(f"The directory refused the request: {body['detail']}{reasons}")


def _json_object(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        raise _unexpected(response) from None
    if not isinstance(body, dict):
        raise _unexpected(response)
    return body


def _unexpected(response: httpx.Response) -> DirectoryRefused:
    return DirectoryRefused(f"The directory answered HTTP {response.status_code}")
