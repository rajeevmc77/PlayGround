"""The HTTPS run script: settings, the checks before serving, and what it hands the server."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx
import pytest

import directory_mcp_server as script

RealAsyncClient = httpx.AsyncClient
PROJECT_ROOT = Path(script.__file__).resolve().parent.parent
CLIENT_SECRET = "made-up-client-secret"


def _forget_settings(monkeypatch):
    """So that main() never reads this shell's settings."""
    monkeypatch.delenv("DIRECTORY_MCP_PUBLIC_URL", raising=False)
    monkeypatch.delenv("APP_BASE_URL", raising=False)


@pytest.fixture
def cert_dir(tmp_path, monkeypatch):
    _forget_settings(monkeypatch)
    directory = tmp_path / "certs"
    directory.mkdir()
    (directory / "localhost.pem").write_text("cert")
    (directory / "localhost-key.pem").write_text("key")
    return directory


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    _forget_settings(monkeypatch)
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"web": {"client_id": "made-up-id", "client_secret": "s"}}))
    return path


@pytest.fixture
def http_clients(monkeypatch):
    built: list[httpx.AsyncClient] = []

    class RecordedClient(RealAsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(script.httpx, "AsyncClient", RecordedClient)
    return built


class FakeServe:
    def __init__(self):
        self.calls = []

    def __call__(self, app, settings, cert, key):
        self.calls.append((app, settings, cert, key))


def _flags(cert_dir, credentials):
    return ["--cert-dir", str(cert_dir), "--credentials", str(credentials)]


def test_settings_defaults():
    settings = script.load_settings({})

    assert settings.public_url == "https://localhost:8443"
    assert settings.app_base_url == "http://localhost:8000"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8443


def test_settings_from_env_and_port_from_url():
    settings = script.load_settings(
        {
            "DIRECTORY_MCP_PUBLIC_URL": "https://127.0.0.1:9443/",
            "APP_BASE_URL": "http://localhost:9000",
        }
    )

    assert settings.public_url == "https://127.0.0.1:9443"
    assert settings.app_base_url == "http://localhost:9000"
    assert settings.host == "127.0.0.1"
    assert settings.port == 9443


def test_a_public_url_without_a_port_is_refused():
    with pytest.raises(script.SettingsError) as refused:
        script.load_settings({"DIRECTORY_MCP_PUBLIC_URL": "https://localhost"})

    assert "port is required" in str(refused.value)
    assert "https://localhost:8443" in str(refused.value)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://localhost:8443",
        "localhost:8443",
        "https://example.com:8443",
        "https://localhost.example.com",
        "https://localhost:8443/mcp",
        "https://localhost:8443//",
        "https://localhost:8443?a=1",
        "https://localhost:8443?",
        "https://localhost:8443#top",
        "https://user:hunter2@localhost:8443",
        "https://localhost:notaport",
        "https://localhost:70000",
        "https://localhost:0",
        "https://localhost:",
        "https://[::1",
    ],
)
def test_unusable_public_url_is_refused(url):
    with pytest.raises(script.SettingsError) as refused:
        script.load_settings({"DIRECTORY_MCP_PUBLIC_URL": url})

    assert "DIRECTORY_MCP_PUBLIC_URL" in str(refused.value)
    assert "hunter2" not in str(refused.value)


@pytest.mark.parametrize(
    ("url", "used"),
    [
        ("http://localhost:8000/", "http://localhost:8000"),
        ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
        ("http://[::1]:8000", "http://[::1]:8000"),
        ("http://localhost", "http://localhost"),
        ("https://directory.example.com/app/", "https://directory.example.com/app"),
    ],
)
def test_usable_app_url(url, used):
    assert script.load_settings({"APP_BASE_URL": url}).app_base_url == used


UNSAFE_APP_URLS = [
    "",
    "localhost:8000",
    "ftp://localhost:8000",
    "http://",
    "https://",
    "http://localhost.evil.io",
    "http://localhost@evil.io",
    "http://evil.io",
    "http://192.168.1.10:8000",
    "http://[::1]evil.io",
    "http://[::1",
    "http://localhost:notaport",
    "http://localhost:70000",
    "https://user:hunter2@directory.example.com",
    "http://localhost:8000?a=1",
    "http://localhost:8000?",
    "http://localhost:8000#top",
    "http://localhost:8000#",
]


@pytest.mark.parametrize("url", UNSAFE_APP_URLS)
def test_unsafe_app_url_is_refused_without_quoting_it(url):
    with pytest.raises(script.SettingsError) as refused:
        script.load_settings({"APP_BASE_URL": url})

    assert str(refused.value) == script.BAD_APP_URL


def test_main_with_an_unsafe_app_url_returns_1(monkeypatch, cert_dir, credentials, capsys):
    monkeypatch.setenv("APP_BASE_URL", "http://user:hunter2@evil.io")
    serve = FakeServe()

    status = script.main(_flags(cert_dir, credentials), serve=serve)

    error = capsys.readouterr().err
    assert status == 1
    assert serve.calls == []
    assert "APP_BASE_URL" in error
    assert "hunter2" not in error and "evil.io" not in error


@pytest.mark.parametrize("missing", ["localhost.pem", "localhost-key.pem"])
def test_missing_certificate_message_names_mkcert(cert_dir, missing):
    (cert_dir / missing).unlink()

    message = script.missing_certificate_message(cert_dir)

    commands = [line.strip() for line in message.splitlines() if line.startswith(" ")]
    assert commands == [
        "mkcert -install",
        f"mkdir -p {cert_dir}",
        f"mkcert -cert-file {cert_dir}/localhost.pem -key-file {cert_dir}/localhost-key.pem "
        "localhost 127.0.0.1",
    ]
    assert "first time only" in message


def test_no_certificate_message_when_both_files_exist(cert_dir):
    assert script.missing_certificate_message(cert_dir) is None


def test_main_without_certs_returns_1(tmp_path, credentials, capsys):
    serve = FakeServe()

    status = script.main(_flags(tmp_path / "none", credentials), serve=serve)

    assert status == 1
    assert serve.calls == []
    assert "mkcert -cert-file" in capsys.readouterr().err


def test_main_with_a_bad_public_url_returns_1(monkeypatch, cert_dir, credentials, capsys):
    monkeypatch.setenv("DIRECTORY_MCP_PUBLIC_URL", "http://localhost:8443")
    serve = FakeServe()

    status = script.main(_flags(cert_dir, credentials), serve=serve)

    error = capsys.readouterr().err
    assert status == 1
    assert serve.calls == []
    assert "DIRECTORY_MCP_PUBLIC_URL" in error
    assert "Traceback" not in error


@pytest.mark.parametrize(
    "content",
    [
        None,
        f"not json {CLIENT_SECRET}",
        json.dumps([CLIENT_SECRET]),
        json.dumps({"installed": {"client_id": "i", "client_secret": CLIENT_SECRET}}),
        json.dumps({"web": {"client_secret": CLIENT_SECRET}}),
        json.dumps({"web": CLIENT_SECRET}),
        json.dumps({"web": {"client_id": "", "client_secret": CLIENT_SECRET}}),
    ],
)
def test_main_with_unusable_credentials_returns_1(tmp_path, cert_dir, content, capsys):
    path = tmp_path / "client.json"
    if content is not None:
        path.write_text(content)
    serve = FakeServe()

    status = script.main(_flags(cert_dir, path), serve=serve)

    output = capsys.readouterr()
    assert status == 1
    assert serve.calls == []
    assert str(path) in output.err
    assert CLIENT_SECRET not in output.out + output.err


def test_main_serves_with_tls_files(cert_dir, credentials):
    serve = FakeServe()

    status = script.main(_flags(cert_dir, credentials), serve=serve)

    assert status == 0
    [(_app, settings, cert, key)] = serve.calls
    assert settings == script.load_settings({})
    assert (cert, key) == (cert_dir / "localhost.pem", cert_dir / "localhost-key.pem")


def test_the_served_app_signs_in_with_the_web_client_from_the_credentials(cert_dir, credentials):
    serve = FakeServe()
    script.main(_flags(cert_dir, credentials), serve=serve)
    [(app, *_)] = serve.calls

    async def sign_in_redirect():
        transport = httpx.ASGITransport(app=app)
        async with RealAsyncClient(transport=transport, base_url="https://localhost:8443") as web:
            redirect_uri = "http://localhost:5555/callback"
            registered = await web.post("/register", json={"redirect_uris": [redirect_uri]})
            query = {
                "response_type": "code",
                "client_id": registered.json()["client_id"],
                "redirect_uri": redirect_uri,
                "code_challenge": "c" * 43,
                "code_challenge_method": "S256",
            }
            return await web.get("/authorize", params=query)

    google = urlsplit(anyio.run(sign_in_redirect).headers["location"])

    assert google.netloc == "accounts.google.com"
    assert parse_qs(google.query)["client_id"] == ["made-up-id"]
    assert parse_qs(google.query)["redirect_uri"] == [
        "https://localhost:8443/oauth/google/callback"
    ]


def test_the_http_client_waits_60_seconds_and_closes_with_the_server(
    cert_dir, credentials, http_clients
):
    open_while_serving = []

    def serve(app, settings, cert, key):
        async def run_server():
            async with app.router.lifespan_context(app):
                open_while_serving.append(not http_clients[0].is_closed)

        anyio.run(run_server)

    script.main(_flags(cert_dir, credentials), serve=serve)

    [client] = http_clients
    assert client.timeout == httpx.Timeout(60)
    assert open_while_serving == [True]
    assert client.is_closed


class RecordingProxy(BaseHTTPRequestHandler):
    """Stands in for a proxy: notes each request line and answers 200."""

    def do_GET(self):
        self.server.seen.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def proxy(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), RecordingProxy)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ("HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{server.server_port}")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    yield server
    server.shutdown()
    server.server_close()


def _unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _get(url: str) -> None:
    async def get():
        async with script.build_http_client() as client:
            await client.get(url, headers={"Authorization": "Bearer google-token"})

    anyio.run(get)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_a_loopback_request_never_reaches_a_proxy(proxy, host):
    url = f"http://{host}:{_unused_port()}/api/users"

    with pytest.raises(httpx.ConnectError):
        _get(url)

    assert proxy.seen == []


def test_other_hosts_still_use_the_proxy(proxy):
    _get("http://directory.invalid/api/users")

    assert proxy.seen == ["http://directory.invalid/api/users"]


def test_default_serve_uses_tls_on_loopback_without_an_access_log(
    monkeypatch, cert_dir, credentials
):
    runs = []
    monkeypatch.setattr(script.uvicorn, "run", lambda app, **options: runs.append(options))

    status = script.main(_flags(cert_dir, credentials))

    assert status == 0
    assert runs == [
        {
            "host": "127.0.0.1",
            "port": 8443,
            "ssl_certfile": str(cert_dir / "localhost.pem"),
            "ssl_keyfile": str(cert_dir / "localhost-key.pem"),
            "access_log": False,
        }
    ]


def test_default_paths_are_in_the_project_root():
    args = script.parse_args([])

    assert args.cert_dir == PROJECT_ROOT / "certs"
    assert args.credentials == PROJECT_ROOT / "credentials.json"
