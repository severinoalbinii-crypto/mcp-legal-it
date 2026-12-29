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

    for name in (*remote_auth._REQUIRED, *remote_auth._HOSTED_MARKERS, remote_auth._LOCAL_SWITCH):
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
