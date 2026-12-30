"""Fail-closed GitHub OAuth for the remote (HTTP/SSE) transports.

STDIO keeps the local host's security context and needs no configuration.
A remote server must declare a public HTTPS URL, the credentials of a GitHub
OAuth app and the GitHub accounts allowed in; without them it refuses to start.

The one exception is a container used on one's own computer: it has to be asked
for with MCP_LOCAL_NO_AUTH=1, and is refused as soon as anything says that the
server is published. It is never reached by a missing or mistyped variable.

Logins are kept on the server's disk, or, with MCP_OAUTH_STORAGE_URL, encrypted
in an external Redis: needed where the disk is wiped at every restart.

No secret is hardcoded or printed by this module.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

_REQUIRED = (
    "GITHUB_CLIENT_ID",
    "GITHUB_CLIENT_SECRET",
    "MCP_PUBLIC_BASE_URL",
    "MCP_ALLOWED_GITHUB_USERS",
)
_LOCAL_SWITCH = "MCP_LOCAL_NO_AUTH"
_STORAGE_URL = "MCP_OAUTH_STORAGE_URL"
#: Set by the hosting platforms themselves: their presence means "published".
_HOSTED_MARKERS = (
    "RENDER", "K_SERVICE", "FLY_APP_NAME", "RAILWAY_ENVIRONMENT",
    "DYNO", "WEBSITE_HOSTNAME", "KUBERNETES_SERVICE_HOST",
)


def _value(name: str) -> str:
    return os.environ.get(name, "").strip()


def _local_without_auth() -> bool:
    """Whether the operator asked for an open server on their own computer."""
    if _value(_LOCAL_SWITCH) != "1":
        return False
    conflicts = [name for name in (*_REQUIRED, *_HOSTED_MARKERS) if _value(name)]
    if conflicts:
        raise RuntimeError(
            f"{_LOCAL_SWITCH}=1 is only for a server on your own computer, "
            "but this one looks published: " + ", ".join(conflicts)
        )
    return True


def _required_environment() -> dict[str, str]:
    values = {name: _value(name) for name in _REQUIRED}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise RuntimeError(
            "Remote MCP authentication is required. Missing environment: "
            + ", ".join(missing)
            + f". For a server on your own computer only: {_LOCAL_SWITCH}=1"
        )
    return values


def _login_storage(encryption_secret: str):
    """Encrypted Redis store for the logins, or None for FastMCP's own disk store."""
    url = _value(_STORAGE_URL)
    if not url:
        return None
    # Messages name the variable only: the URL contains the password.
    try:
        parsed = urlsplit(url)
        host, _ = parsed.hostname or "", parsed.port
    except ValueError:
        raise RuntimeError(f"{_STORAGE_URL} is not a valid URL.") from None
    if parsed.scheme not in ("redis", "rediss") or not host:
        raise RuntimeError(f"{_STORAGE_URL} must be a rediss:// URL.")
    # A name without dots is only reachable inside the host's private network.
    private = host in ("127.0.0.1", "::1") or not set(".:") & set(host)
    if parsed.scheme == "redis" and not private:
        raise RuntimeError(f"{_STORAGE_URL} must use rediss:// (TLS) over the internet.")

    try:
        from key_value.aio.stores.redis import RedisStore
        from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
        from redis.asyncio import Redis
        from redis.asyncio.retry import Retry
        from redis.backoff import ExponentialBackoff
    except ImportError:
        raise RuntimeError(
            f"{_STORAGE_URL} needs the 'remote' extra: pip install 'mcp-legal-it[remote]'"
        ) from None

    # FastMCP answers 401 when the store fails, and the client then drops a valid
    # login: retry short interruptions and connections closed while idle.
    client = Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
        health_check_interval=30,
        retry=Retry(ExponentialBackoff(cap=1, base=0.1), 3),
    )
    return FernetEncryptionWrapper(
        key_value=RedisStore(client=client),
        source_material=encryption_secret,
        salt="mcp-legal-it-oauth-storage",
        # After a change of secret the old logins are ignored, not an error.
        raise_on_decryption_error=False,
    )


def configure_remote_auth():
    """Return (OAuth provider, middlewares); refuse unprotected HTTP/SSE startup."""
    transport = _value("MCP_TRANSPORT").lower() or "stdio"
    if transport == "stdio":
        return None, []
    if transport not in ("http", "sse"):
        raise ValueError(f"Unsupported MCP_TRANSPORT: {transport!r}")
    if _local_without_auth():
        return None, []

    values = _required_environment()
    public_url = values["MCP_PUBLIC_BASE_URL"].rstrip("/")
    parsed = urlsplit(public_url)
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise RuntimeError("MCP_PUBLIC_BASE_URL must be a root HTTPS URL.")

    allowed = frozenset(
        user.strip().casefold()
        for user in values["MCP_ALLOWED_GITHUB_USERS"].split(",")
        if user.strip()
    )
    if not allowed:
        raise RuntimeError("MCP_ALLOWED_GITHUB_USERS must name at least one account.")

    from fastmcp.exceptions import McpError, PromptError, ResourceError, ToolError
    from fastmcp.server.auth.providers.github import GitHubProvider
    from fastmcp.server.dependencies import get_access_token
    from fastmcp.server.middleware import Middleware, MiddlewareContext
    from mcp.types import ErrorData

    provider = GitHubProvider(
        client_id=values["GITHUB_CLIENT_ID"],
        client_secret=values["GITHUB_CLIENT_SECRET"],
        base_url=public_url,
        redirect_path="/auth/callback",
        client_storage=_login_storage(values["GITHUB_CLIENT_SECRET"]),
    )

    class AllowedGitHubUsers(Middleware):
        """Restrict every MCP request to the configured GitHub accounts."""

        @staticmethod
        def _authorized() -> bool:
            token = get_access_token()
            login = token.claims.get("login") if token is not None else None
            return isinstance(login, str) and login.casefold() in allowed

        async def on_request(self, context: MiddlewareContext, call_next):
            if not self._authorized():
                raise McpError(ErrorData(code=-32000, message="GitHub account is not authorized"))
            return await call_next(context)

        async def on_call_tool(self, context: MiddlewareContext, call_next):
            if not self._authorized():
                raise ToolError("GitHub account is not authorized")
            return await call_next(context)

        async def on_read_resource(self, context: MiddlewareContext, call_next):
            if not self._authorized():
                raise ResourceError("GitHub account is not authorized")
            return await call_next(context)

        async def on_get_prompt(self, context: MiddlewareContext, call_next):
            if not self._authorized():
                raise PromptError("GitHub account is not authorized")
            return await call_next(context)

    return provider, [AllowedGitHubUsers()]
