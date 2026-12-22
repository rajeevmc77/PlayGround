"""Run the directory MCP server over HTTPS on this machine, for Claude to connect to.

    python src/directory_mcp_server.py          # https://localhost:8443/mcp

Needs the web app running (source start.sh), a mkcert certificate in certs/ and the Web client's
credentials.json; CLAUDE.md has the setup. DIRECTORY_MCP_PUBLIC_URL and APP_BASE_URL come from
the environment.
"""

import argparse
import os
import shlex
import sys
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

import httpx
import uvicorn
from starlette.applications import Starlette

sys.path.insert(0, str(Path(__file__).resolve().parent))

from directory_mcp.directory_api import DirectoryApi  # noqa: E402
from directory_mcp.oauth.google import GoogleOAuth, load_google_client  # noqa: E402
from directory_mcp.oauth.provider import DirectoryOAuthProvider  # noqa: E402
from directory_mcp.server import GOOGLE_CALLBACK_PATH, build_app, build_server  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CERT_NAME = "localhost.pem"
KEY_NAME = "localhost-key.pem"
DEFAULT_PUBLIC_URL = "https://localhost:8443"
DEFAULT_APP_URL = "http://localhost:8000"
# Loopback only: the OAuth server's client registration is open to anyone who can reach it.
BIND_HOST = "127.0.0.1"
PUBLIC_HOSTS = ("localhost", "127.0.0.1")
# As urlsplit names them: [::1] without its brackets.
PLAIN_HTTP_HOSTS = ("localhost", "127.0.0.1", "::1")
HTTP_TIMEOUT_SECONDS = 60
# Never through a proxy: the request to the web app carries the user's Google token.
DIRECT_MOUNTS = {"all://localhost": None, "all://127.0.0.1": None, "all://[::1]": None}
BAD_PUBLIC_URL = (
    "DIRECTORY_MCP_PUBLIC_URL must be https on localhost or 127.0.0.1; a port is required "
    "(for example https://localhost:8443) and nothing may follow it."
)
BAD_APP_URL = (
    "APP_BASE_URL must be an https URL, or http on localhost, 127.0.0.1 or [::1], "
    "with no user name, query or fragment."
)


class SettingsError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    public_url: str
    app_base_url: str
    host: str
    port: int


Serve = Callable[[Starlette, Settings, Path, Path], None]


def load_settings(env: Mapping[str, str]) -> Settings:
    public_url = env.get("DIRECTORY_MCP_PUBLIC_URL", DEFAULT_PUBLIC_URL).removesuffix("/")
    return Settings(
        public_url=public_url,
        app_base_url=_checked_app_url(env.get("APP_BASE_URL", DEFAULT_APP_URL)),
        host=BIND_HOST,
        port=_public_port(public_url),
    )


def _public_port(public_url: str) -> int:
    """The port in `public_url`, after checking the whole of it is a loopback https origin."""
    parts, port = _split_url(public_url, BAD_PUBLIC_URL)
    host = parts.hostname
    if host not in PUBLIC_HOSTS or not port or public_url != f"https://{host}:{port}":
        raise SettingsError(BAD_PUBLIC_URL)
    return port


def _checked_app_url(url: str) -> str:
    """`url` less one trailing slash, if the user's Google token is safe to send there."""
    app_url = url.removesuffix("/")
    parts, _port = _split_url(app_url, BAD_APP_URL)
    extras = "@" in parts.netloc or "?" in app_url or "#" in app_url
    if extras or not _protects_the_token(parts):
        raise SettingsError(BAD_APP_URL)
    return app_url


def _protects_the_token(parts: SplitResult) -> bool:
    if parts.scheme == "https":
        return bool(parts.hostname)
    return parts.scheme == "http" and parts.hostname in PLAIN_HTTP_HOSTS


def _split_url(url: str, problem: str) -> tuple[SplitResult, int | None]:
    """The parts of `url` and its port; a SettingsError saying `problem` if it cannot be read."""
    try:
        parts = urlsplit(url)
        return parts, parts.port
    except ValueError:
        raise SettingsError(problem) from None


def missing_certificate_message(cert_dir: Path) -> str | None:
    cert, key = cert_dir / CERT_NAME, cert_dir / KEY_NAME
    if cert.is_file() and key.is_file():
        return None
    return (
        f"No TLS certificate in {cert_dir}. Create one with the commands below. The first "
        "makes this Mac trust mkcert's certificates and is needed the first time only.\n"
        "  mkcert -install\n"
        f"  mkdir -p {_quoted(cert_dir)}\n"
        f"  mkcert -cert-file {_quoted(cert)} -key-file {_quoted(key)} localhost 127.0.0.1"
    )


def _quoted(path: Path) -> str:
    return shlex.quote(str(path))


def _google_client(path: Path) -> tuple[str, str]:
    """As load_google_client, but any fault is a SettingsError that quotes none of the file."""
    try:
        client_id, client_secret = load_google_client(path)
    except (OSError, ValueError, KeyError, TypeError):
        raise _unusable_client(path) from None
    if not (_is_filled(client_id) and _is_filled(client_secret)):
        raise _unusable_client(path)
    return client_id, client_secret


def _is_filled(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _unusable_client(path: Path) -> SettingsError:
    return SettingsError(
        f"Cannot use the Google client in {path}: it must be the credentials.json of a "
        "Web application OAuth client."
    )


def build_http_client() -> httpx.AsyncClient:
    """For Google and the web app; only Google may be reached through a configured proxy."""
    return httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, mounts=DIRECT_MOUNTS)


def build_https_app(
    settings: Settings, client_id: str, client_secret: str, http: httpx.AsyncClient
) -> Starlette:
    """The MCP app with its parts wired together; `http` is closed when the app shuts down."""
    redirect_uri = f"{settings.public_url}{GOOGLE_CALLBACK_PATH}"
    google = GoogleOAuth(client_id, client_secret, redirect_uri, http)
    directory = DirectoryApi(settings.app_base_url, http)
    server = build_server(DirectoryOAuthProvider(google), directory, settings.public_url)
    app = build_app(server, settings.public_url)
    _close_on_shutdown(app, http)
    return app


def _close_on_shutdown(app: Starlette, http: httpx.AsyncClient) -> None:
    """Closes `http` in the server's own event loop, where its connections were opened."""
    serving = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(running: Starlette):
        async with http, serving(running) as state:
            yield state

    app.router.lifespan_context = lifespan


def serve_https(app: Starlette, settings: Settings, cert: Path, key: Path) -> None:
    # No access log: it would record Google's one-time code from the callback URL.
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        ssl_certfile=str(cert),
        ssl_keyfile=str(key),
        access_log=False,
    )


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cert-dir", type=Path, default=PROJECT_ROOT / "certs")
    parser.add_argument("--credentials", type=Path, default=PROJECT_ROOT / "credentials.json")
    return parser.parse_args(argv)


def _checked_setup(args: argparse.Namespace) -> tuple[Settings, tuple[str, str]]:
    settings = load_settings(os.environ)
    problem = missing_certificate_message(args.cert_dir)
    if problem:
        raise SettingsError(problem)
    return settings, _google_client(args.credentials)


def main(argv: list[str] | None = None, *, serve: Serve | None = None) -> int:
    args = parse_args(argv)
    try:
        settings, (client_id, client_secret) = _checked_setup(args)
    except SettingsError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    http = build_http_client()
    app = build_https_app(settings, client_id, client_secret, http)
    (serve or serve_https)(app, settings, args.cert_dir / CERT_NAME, args.cert_dir / KEY_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
