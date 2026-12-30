"""Fail-closed GitHub OAuth tests; no real credentials or external requests."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.remote_auth import configure_remote_auth


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """The outcome depends on these names only: none may leak in from the host."""
    from src import remote_auth

    for name in (
        *remote_auth._REQUIRED, *remote_auth._HOSTED_MARKERS,
        remote_auth._LOCAL_SWITCH, remote_auth._STORAGE_URL,
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def oauth_env(monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "http")
    monkeypatch.setenv("GITHUB_CLIENT_ID", "unit-test-client")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "unit-test-placeholder-not-real")
    monkeypatch.setenv("MCP_PUBLIC_BASE_URL", "https://mcp.example.invalid")
    monkeypatch.setenv("MCP_ALLOWED_GITHUB_USERS", "utente-di-prova")


def test_stdio_keeps_local_behavior(monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")
    monkeypatch.delenv("GITHUB_CLIENT_SECRET", raising=False)
    assert configure_remote_auth() == (None, [])


@pytest.mark.parametrize("transport", ["http", "sse"])
def test_remote_without_credentials_refuses_to_start(monkeypatch, transport):
    monkeypatch.setenv("MCP_TRANSPORT", transport)
    for key in (
        "GITHUB_CLIENT_ID",
        "GITHUB_CLIENT_SECRET",
        "MCP_PUBLIC_BASE_URL",
        "MCP_ALLOWED_GITHUB_USERS",
    ):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError, match="Remote MCP authentication is required"):
        configure_remote_auth()


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://mcp.example.invalid",
        "https://mcp.example.invalid/mcp",
        "https://mcp.example.invalid?admin=1",
        "https://user:pass@mcp.example.invalid",
        "localhost:8000",
    ],
)
def test_invalid_public_url_refused(oauth_env, monkeypatch, bad_url):
    monkeypatch.setenv("MCP_PUBLIC_BASE_URL", bad_url)
    with pytest.raises(RuntimeError, match="root HTTPS URL"):
        configure_remote_auth()


@pytest.mark.parametrize(
    ("login", "accepted"),
    [
        ("utente-di-prova", True),
        ("UTENTE-DI-PROVA", True),
        ("someone-else", False),
        ("utente-di-prova-2", False),
        ("", False),
        (None, False),
    ],
)
def test_account_allowlist_applies_to_requests(oauth_env, monkeypatch, login, accepted):
    """Only exact configured GitHub login reaches MCP request handlers."""
    import fastmcp.server.auth.providers.github as github
    import fastmcp.server.dependencies as dependencies

    token = None if login is None else SimpleNamespace(claims={"login": login})
    monkeypatch.setattr(dependencies, "get_access_token", lambda: token)

    with patch.object(github, "GitHubProvider") as provider_type:
        provider, middlewares = configure_remote_auth()

    provider_type.assert_called_once()
    assert provider is provider_type.return_value
    assert len(middlewares) == 1
    middleware = middlewares[0]

    async def allowed_next(_):
        return "permitted"

    if accepted:
        assert asyncio.run(middleware.on_request(None, allowed_next)) == "permitted"
    else:
        with pytest.raises(Exception, match="not authorized"):
            asyncio.run(middleware.on_request(None, allowed_next))


@pytest.mark.parametrize("transport", ["invalid", "tcp", "ws"])
def test_unsupported_transport_refuses(monkeypatch, transport):
    monkeypatch.setenv("MCP_TRANSPORT", transport)
    with pytest.raises(ValueError, match="Unsupported MCP_TRANSPORT"):
        configure_remote_auth()


@pytest.mark.parametrize("value", ["", "  ", "stdio", "STDIO"])
def test_blank_or_stdio_transport_stays_local(monkeypatch, value):
    monkeypatch.setenv("MCP_TRANSPORT", value)
    assert configure_remote_auth() == (None, [])


@pytest.mark.parametrize("name", [
    "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET", "MCP_PUBLIC_BASE_URL", "MCP_ALLOWED_GITHUB_USERS",
])
def test_each_missing_variable_refuses_to_start(oauth_env, monkeypatch, name):
    monkeypatch.setenv(name, "  ")
    with pytest.raises(RuntimeError, match=name) as error:
        configure_remote_auth()
    assert "unit-test-placeholder-not-real" not in str(error.value)


def test_local_container_has_to_be_asked_for(monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "http")
    monkeypatch.setenv("MCP_LOCAL_NO_AUTH", "1")
    assert configure_remote_auth() == (None, [])


@pytest.mark.parametrize("value", ["", "0", "no", "off", "true", "yes"])
def test_only_the_exact_switch_opens_the_server(monkeypatch, value):
    monkeypatch.setenv("MCP_TRANSPORT", "http")
    monkeypatch.setenv("MCP_LOCAL_NO_AUTH", value)
    with pytest.raises(RuntimeError, match="authentication is required"):
        configure_remote_auth()


@pytest.mark.parametrize("name", ["RENDER", "K_SERVICE", "MCP_PUBLIC_BASE_URL", "GITHUB_CLIENT_ID"])
def test_a_published_server_can_never_be_opened(monkeypatch, name):
    monkeypatch.setenv("MCP_TRANSPORT", "http")
    monkeypatch.setenv("MCP_LOCAL_NO_AUTH", "1")
    monkeypatch.setenv(name, "true")
    with pytest.raises(RuntimeError, match=name):
        configure_remote_auth()


def test_http_requests_end_to_end(oauth_env, monkeypatch):
    """The real HTTP application: no token, a refused account, an allowed one.

    Only GitHub's own answer about the token is simulated.
    """
    import httpx
    from fastmcp import FastMCP
    from fastmcp.server.auth import AccessToken

    provider, middlewares = configure_remote_auth()

    async def verify(token):
        login = {"good": "Utente-di-Prova", "other": "someone-else"}.get(token)
        return login and AccessToken(token=token, client_id="1", scopes=["user"], claims={"login": login})

    monkeypatch.setattr(provider, "verify_token", verify)
    server = FastMCP("e2e", auth=provider)
    for middleware in middlewares:
        server.add_middleware(middleware)

    @server.tool
    def segreto() -> str:
        return "contenuto riservato"

    async def run():
        app = server.http_app(path="/mcp", stateless_http=True, json_response=True)
        transport = httpx.ASGITransport(app=app)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=transport, base_url="https://mcp.example.invalid"
        ) as client:
            async def call(token, method, params):
                headers = {"Accept": "application/json, text/event-stream"}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
                return await client.post("/mcp", json=body, headers=headers)

            tool = ("tools/call", {"name": "segreto", "arguments": {}})
            for token in (None, "invented"):
                for request in (("tools/list", {}), tool):
                    assert (await call(token, *request)).status_code == 401
            for request in (("tools/list", {}), ("resources/list", {}), ("prompts/list", {}), tool):
                refused = (await call("other", *request)).text
                assert "not authorized" in refused
                assert "segreto" not in refused and "riservato" not in refused
            assert "segreto" in (await call("good", "tools/list", {})).text
            assert "contenuto riservato" in (await call("good", *tool)).text

    asyncio.run(run())


def test_live_provider_integration_smoke(oauth_env):
    """Create the actual GitHubProvider and register the middleware in FastMCP.

    This catches configuration/API mismatches hidden by the mocked allowlist tests.
    It does not authenticate against GitHub or perform external requests.
    """
    from fastmcp import FastMCP
    from fastmcp.server.auth.providers.github import GitHubProvider

    provider, middlewares = configure_remote_auth()
    assert isinstance(provider, GitHubProvider)
    mcp = FastMCP("OAuth smoke test", auth=provider)
    for middleware in middlewares:
        mcp.add_middleware(middleware)
    assert mcp is not None


# --- MCP_OAUTH_STORAGE_URL: logins kept across restarts -----------------------

def _login_and_call(monkeypatch, steps):
    """Run `steps(new_process)`; each new_process() is a freshly started server.

    Only GitHub is simulated (code exchange and account lookup). Registration,
    consent, callback, token issue and token check are FastMCP's real ones.
    """
    import base64
    import hashlib
    import re
    from contextlib import asynccontextmanager
    from urllib.parse import parse_qs, urlsplit

    import httpx
    from authlib.integrations.httpx_client import AsyncOAuth2Client
    from fastmcp import FastMCP
    from fastmcp.server.auth import AccessToken
    from fastmcp.server.auth.providers.github import GitHubTokenVerifier

    async def fetch_token(self, **_):
        return {"access_token": "gho_token-riservato", "token_type": "bearer", "scope": "user"}

    async def verify(self, token):
        if token != "gho_token-riservato":
            return None
        return AccessToken(token=token, client_id="1", scopes=["user"], claims={"login": "utente-di-prova"})

    monkeypatch.setattr(AsyncOAuth2Client, "fetch_token", fetch_token)
    monkeypatch.setattr(GitHubTokenVerifier, "verify_token", verify)
    base = "https://mcp.example.invalid"

    class Process:
        def __init__(self, client):
            self.client = client

        async def login(self):
            redirect = "http://localhost:9999/callback"
            client = (await self.client.post("/register", json={
                "redirect_uris": [redirect], "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            })).json()
            verifier = "v" * 64
            digest = hashlib.sha256(verifier.encode()).digest()
            page = await self.client.get("/authorize", params={
                "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect,
                "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
                "code_challenge_method": "S256", "state": "s", "resource": f"{base}/mcp",
            }, follow_redirects=True)
            form = dict(re.findall(r'name="(txn_id|csrf_token)" value="([^"]+)"', page.text))
            to_github = await self.client.post("/consent", data={**form, "action": "approve"})
            state = parse_qs(urlsplit(to_github.headers["location"]).query)["state"][0]
            back = await self.client.get("/auth/callback", params={"code": "c", "state": state})
            code = parse_qs(urlsplit(back.headers["location"]).query)["code"][0]
            answer = await self.client.post("/token", data={
                "grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                "client_id": client["client_id"], "code_verifier": verifier,
            })
            assert answer.status_code == 200, answer.text
            return answer.json()["access_token"]

        async def status(self, token):
            return (await self.client.post(
                "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                headers={
                    "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}",
                },
            ))

    @asynccontextmanager
    async def new_process():
        provider, middlewares = configure_remote_auth()
        server = FastMCP("restart", auth=provider)
        for middleware in middlewares:
            server.add_middleware(middleware)
        app = server.http_app(path="/mcp", stateless_http=True, json_response=True)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=base
        ) as client:
            yield Process(client)

    asyncio.run(steps(new_process))


@pytest.fixture
def redis_server(monkeypatch):
    """An in-memory Redis that outlives the processes using it."""
    import fakeredis
    import redis.asyncio

    server = fakeredis.FakeServer()

    def from_url(url, **options):
        return fakeredis.FakeAsyncRedis(server=server, decode_responses=options["decode_responses"])

    monkeypatch.setattr(redis.asyncio.Redis, "from_url", from_url)
    monkeypatch.setenv("MCP_OAUTH_STORAGE_URL", "rediss://default:pw@redis.example.invalid:6379")
    return server


def _wipe_disk(monkeypatch, tmp_path, name):
    import fastmcp

    monkeypatch.setattr(fastmcp.settings, "home", tmp_path / name)


def test_login_survives_a_restart_with_external_storage(oauth_env, monkeypatch, tmp_path, redis_server):
    import fakeredis

    async def steps(new_process):
        _wipe_disk(monkeypatch, tmp_path, "one")
        async with new_process() as first:
            token = await first.login()
            assert (await first.status(token)).status_code == 200
        _wipe_disk(monkeypatch, tmp_path, "two")
        async with new_process() as second:
            assert (await second.status(token)).status_code == 200

        stored = fakeredis.FakeAsyncRedis(server=redis_server, decode_responses=True)
        values = [await stored.get(key) for key in await stored.keys("*")]
        assert values and not any("gho_token-riservato" in value for value in values)

        # The saved login gives no access to an account taken off the list.
        monkeypatch.setenv("MCP_ALLOWED_GITHUB_USERS", "someone-else")
        async with new_process() as third:
            assert "not authorized" in (await third.status(token)).text

        # Another secret: old logins are unreadable, the server still works.
        monkeypatch.setenv("MCP_ALLOWED_GITHUB_USERS", "utente-di-prova")
        monkeypatch.setenv("GITHUB_CLIENT_SECRET", "another-placeholder-not-real")
        async with new_process() as fourth:
            assert (await fourth.status(token)).status_code == 401
            assert (await fourth.status(await fourth.login())).status_code == 200

    _login_and_call(monkeypatch, steps)


def test_login_is_lost_with_the_disk_without_external_storage(oauth_env, monkeypatch, tmp_path):
    """The behaviour the variable exists for; also proves the test above can fail."""
    async def steps(new_process):
        _wipe_disk(monkeypatch, tmp_path, "one")
        async with new_process() as first:
            token = await first.login()
            assert (await first.status(token)).status_code == 200
        _wipe_disk(monkeypatch, tmp_path, "two")
        async with new_process() as second:
            assert (await second.status(token)).status_code == 401

    _login_and_call(monkeypatch, steps)


@pytest.mark.parametrize("url", [
    "https://redis.example.invalid", "redis.example.invalid:6379", "rediss://",
    "redis://default:parola-segreta@redis.example.invalid:6379",
    "redis://default:parola-segreta@[2001:db8::1]:6379",
    "rediss://default:parola-segreta@redis.example.invalid:porta",
])
def test_unsafe_or_invalid_storage_url_refuses_to_start(oauth_env, monkeypatch, url):
    monkeypatch.setenv("MCP_OAUTH_STORAGE_URL", url)
    with pytest.raises(RuntimeError, match="MCP_OAUTH_STORAGE_URL") as error:
        configure_remote_auth()
    assert "parola-segreta" not in str(error.value)


@pytest.mark.parametrize("url", [
    "rediss://default:pw@redis.example.invalid:6379", "redis://red-abc123:6379",
    "redis://localhost:6379", "redis://127.0.0.1:6379", "redis://[::1]:6379",
])
def test_accepted_storage_urls(oauth_env, monkeypatch, url):
    monkeypatch.setenv("MCP_OAUTH_STORAGE_URL", url)
    provider, _ = configure_remote_auth()
    assert provider is not None
