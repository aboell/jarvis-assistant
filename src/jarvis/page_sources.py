"""Where a custom page's data comes from (PAGES in SETTINGS): an MCP server or a web API that answers JSON.

READ ONLY, TWICE.
  * MCP: only tools the server marks read-only (readOnlyHint) AND whose names are reads (get_ / list_ / search_ /
    find_ / read_ / report_ / query_ / fetch_ / describe_ / count_) are offered, and any other name is refused when
    it is called, so a page can never change anything on the server.
  * Web: GET only.

Sign-in for MCP servers: none, a bearer token, or OAuth (SIGN IN in SETTINGS opens the server's sign-in page in
the browser; the tokens are kept in data/pages/oauth-<connection>.json and refresh on their own). Secrets (tokens,
passwords, API keys) are kept in data/pages/secrets.json and never sent to the HUD.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import threading
import time
import webbrowser
from concurrent.futures import Future
from urllib.parse import urlencode, urljoin, urlparse

from .config import PROJECT_ROOT

log = logging.getLogger(__name__)
PAGES_DIR = PROJECT_ROOT / "data" / "pages"
READ_NAME = re.compile(r"^(get|list|search|find|read|report|query|fetch|describe|count)_", re.I)
CALL_TIMEOUT = 60
MAX_BYTES = 4 * 1024 * 1024          # a web answer bigger than this is refused
CALLBACK_PORT = 8781
TOOLS_RECHECK = 3600                # a tool the kept list lacks is looked for again at most hourly


class NeedsSignIn(Exception):
    """The connection has no usable sign-in: SIGN IN in SETTINGS > PAGES."""


def is_read_tool(tool: dict) -> bool:
    ann = tool.get("annotations") or {}
    return bool(ann.get("readOnlyHint")) and bool(READ_NAME.match(tool.get("name", "")))


def skipped_reason(tool: dict) -> str:
    if not (tool.get("annotations") or {}).get("readOnlyHint"):
        return "the server doesn't mark it read-only"
    return "its name isn't a read (get_, list_, report_...)"


# ---------------------------------------------------------------- MCP sign-in storage
class FileStorage:
    """The MCP SDK's TokenStorage in one JSON file, plus what a refresh needs after a restart (expiry, metadata)."""

    def __init__(self, path):
        self.path = path
        self.provider = None

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, **changes) -> None:
        data = self.load()
        data.update(changes)
        ctx = getattr(self.provider, "context", None)
        if ctx is not None and ctx.oauth_metadata is not None:
            data["oauth_metadata"] = ctx.oauth_metadata.model_dump(mode="json", exclude_none=True)
        if ctx is not None and ctx.protected_resource_metadata is not None:
            data["resource_metadata"] = ctx.protected_resource_metadata.model_dump(mode="json", exclude_none=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken

        t = self.load().get("tokens")
        return OAuthToken.model_validate(t) if t else None

    async def set_tokens(self, tokens) -> None:
        self.save(tokens=tokens.model_dump(mode="json", exclude_none=True), saved_at=time.time())

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull

        c = self.load().get("client_info")
        return OAuthClientInformationFull.model_validate(c) if c else None

    async def set_client_info(self, client_info) -> None:
        self.save(client_info=client_info.model_dump(mode="json", exclude_none=True))


def _provider_class():
    from mcp.client.auth import OAuthClientProvider

    class StoredOAuthProvider(OAuthClientProvider):
        """Restores the token's expiry and the server metadata on start, so a stale token is refreshed instead
        of asking for a new browser sign-in."""

        async def _initialize(self) -> None:
            await super()._initialize()
            from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata

            data = self.context.storage.load()
            tok = self.context.current_tokens
            if tok is not None and tok.expires_in and data.get("saved_at"):
                self.context.token_expiry_time = data["saved_at"] + tok.expires_in - 60
            try:
                if data.get("oauth_metadata") and self.context.oauth_metadata is None:
                    self.context.oauth_metadata = OAuthMetadata.model_validate(data["oauth_metadata"])
                if data.get("resource_metadata") and self.context.protected_resource_metadata is None:
                    self.context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(
                        data["resource_metadata"])
            except ValueError:
                log.debug("pages: stored OAuth metadata unreadable", exc_info=True)

    return StoredOAuthProvider


async def wait_for_callback(port: int, timeout: float = 600):
    """A one-shot web server on 127.0.0.1 for the OAuth redirect: returns the code and state."""
    from urllib.parse import parse_qs

    from mcp.shared.auth import AuthorizationCodeResult

    got: asyncio.Future = asyncio.get_running_loop().create_future()

    async def handle(reader, writer):
        try:
            line = (await reader.readline()).decode("latin-1")
            while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                pass
            q = parse_qs(urlparse(line.split(" ")[1] if " " in line else "/").query)
            ok = "code" in q
            body = ("<h2>Connected.</h2><p>You can close this tab and go back to SETTINGS.</p>" if ok else
                    "<h2>The connection wasn't approved.</h2>")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n\r\n"
                         + body.encode())
            await writer.drain()
            if not got.done() and (ok or "error" in q):
                got.set_result(q)
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", port)
    try:
        q = await asyncio.wait_for(got, timeout)
    finally:
        server.close()
    if "code" not in q:
        raise RuntimeError("The sign-in was not approved: " + (q.get("error") or ["?"])[0])
    return AuthorizationCodeResult(code=q["code"][0], state=(q.get("state") or [None])[0],
                                   iss=(q.get("iss") or [None])[0])


# ---------------------------------------------------------------- sources
class MCPSource:
    """One MCP server (streamable HTTP), on a private event-loop thread so plain threads can call it."""

    kind = "mcp"

    def __init__(self, cid: str, conf: dict, secret: dict | None = None, storage_dir=None):
        self.cid, self.url = cid, str(conf.get("url") or "")
        self.auth = conf.get("auth") or "none"           # none | bearer | oauth
        self.scope = (conf.get("scope") or "").strip() or None
        self.port = int(conf.get("callback_port") or CALLBACK_PORT)
        self.secret = secret or {}
        self.storage = FileStorage((storage_dir or PAGES_DIR) / f"oauth-{cid}.json")
        self.interactive = False
        self.provider = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        stored = self.storage.load()
        self.tools: list[dict] = list(stored.get("tools") or [])
        self._listed_at = float(stored.get("tools_at") or 0)
        self._relist = threading.Lock()

    def signed_in(self) -> bool:
        if self.auth != "oauth":
            return True
        data = self.storage.load()
        return bool(data.get("tokens") and data.get("client_info"))

    def _run(self, coro, timeout: float = CALL_TIMEOUT):
        with self._lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=self._loop.run_forever, name=f"page-{self.cid}", daemon=True).start()
        fut: Future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout)

    def _make_provider(self):
        from mcp.shared.auth import OAuthClientMetadata

        async def redirect(url: str) -> None:
            if not self.interactive:
                raise NeedsSignIn("needs a sign-in")
            webbrowser.open(url)

        async def callback():
            if not self.interactive:
                raise NeedsSignIn("needs a sign-in")
            return await wait_for_callback(self.port)

        meta = OAuthClientMetadata(client_name="Jarvis pages (read only)",
                                   redirect_uris=[f"http://127.0.0.1:{self.port}/callback"],
                                   grant_types=["authorization_code", "refresh_token"], response_types=["code"],
                                   token_endpoint_auth_method="none", scope=self.scope)
        p = _provider_class()(server_url=self.url, client_metadata=meta, storage=self.storage,
                              redirect_handler=redirect, callback_handler=callback)
        self.storage.provider = p
        return p

    async def _session(self, fn):
        from mcp.client import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        headers, auth = {}, None
        if self.auth == "bearer" and self.secret.get("token"):
            headers["Authorization"] = f"Bearer {self.secret['token']}"
        elif self.auth == "oauth":
            if self.provider is None:
                self.provider = self._make_provider()
            auth = self.provider
        http = create_mcp_http_client(headers=headers or None, auth=auth)
        async with http:
            async with Client(streamable_http_client(self.url, http_client=http, terminate_on_close=False),
                              mode="legacy", cache=None) as client:
                return await fn(client)

    async def _list(self, client) -> list[dict]:
        res = await client.list_tools()
        return [t.model_dump(mode="json", exclude_none=True, by_alias=True) for t in res.tools]

    def refresh_tools(self) -> list[dict]:
        self.tools = self._run(self._session(self._list))
        self._listed_at = time.time()
        self.storage.save(tools=self.tools, tools_at=self._listed_at)
        return self.tools

    def recheck(self) -> None:
        """A page's REFRESH: a tool the kept list lacks is looked for again now, not after the hour."""
        self._listed_at = 0.0

    def _read_names(self) -> set:
        return {t["name"] for t in self.tools if is_read_tool(t)}

    def _look_again(self, name: str) -> None:
        """A tool not in the kept list (added to the server since): fetch the list again, at most hourly
        (or at once after recheck); panels asking at the same time share one fetch."""
        with self._relist:
            if name in self._read_names():
                return
            if not self.tools or time.time() - self._listed_at >= TOOLS_RECHECK:
                self._listed_at = time.time()             # a failed fetch waits the hour too, not every re-read
                self.refresh_tools()

    def sign_in(self) -> list[dict]:
        """OAuth in the browser (SIGN IN): a fresh sign-in, keeping the app registration."""
        self.interactive = True
        try:
            self.storage.save(tokens=None)
            self.provider = None
            return self.refresh_tools()
        finally:
            self.interactive = False

    def catalog(self, fresh: bool = False) -> dict:
        """For the builder: the read tools (with their inputs) and the ones left out, with why.
        fresh (LOAD TOOLS) asks the server again, so tools added since show up."""
        if fresh or not self.tools:
            self.refresh_tools()
        reads = [{"name": t["name"], "description": (t.get("description") or t.get("title") or "")[:400],
                  "input": t.get("inputSchema") or {}} for t in self.tools if is_read_tool(t)]
        skipped = [{"name": t["name"], "why": skipped_reason(t)} for t in self.tools if not is_read_tool(t)]
        return {"tools": reads, "skipped": skipped}

    def fetch(self, call: dict):
        name = str((call or {}).get("tool") or "")
        if name not in self._read_names():
            self._look_again(name)
            if name not in self._read_names():
                raise PermissionError(f"{name!r} isn't one of this server's read tools; pages only read.")
        if not READ_NAME.match(name):
            raise PermissionError(f"{name!r} isn't a read.")

        async def go(client):
            return await client.call_tool(name, (call or {}).get("args") or {})

        res = self._run(self._session(go))
        texts = [getattr(c, "text", None) for c in res.content or []]
        text = "\n".join(t for t in texts if t)
        if res.is_error:
            raise RuntimeError((text or "the server said no")[:300])
        if getattr(res, "structured_content", None):
            return res.structured_content
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}


class WebSource:
    """A web API that answers JSON: GET only."""

    kind = "web"

    def __init__(self, cid: str, conf: dict, secret: dict | None = None, storage_dir=None):
        self.cid, self.base = cid, str(conf.get("url") or "")
        self.auth = conf.get("auth") or "none"            # none | bearer | header | basic
        self.header = (conf.get("header") or "X-API-Key").strip()
        self.username = conf.get("username") or ""
        self.secret = secret or {}

    def signed_in(self) -> bool:
        return True

    def catalog(self, fresh: bool = False) -> dict:
        return {"tools": [], "skipped": []}

    def url_for(self, call: dict) -> str:
        path = str((call or {}).get("path") or "")
        url = urljoin(self.base.rstrip("/") + "/", path.lstrip("/")) if path else self.base
        q = {k: v for k, v in ((call or {}).get("query") or {}).items() if v not in (None, "")}
        if q:
            url += ("&" if "?" in url else "?") + urlencode(q)
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("Only http:// and https:// addresses.")
        return url

    def headers(self) -> dict:
        h = {"Accept": "application/json", "User-Agent": "Jarvis-pages"}
        s = self.secret.get("token") or ""
        if self.auth == "bearer" and s:
            h["Authorization"] = f"Bearer {s}"
        elif self.auth == "header" and s:
            h[self.header] = s
        elif self.auth == "basic":
            raw = f"{self.username}:{self.secret.get('password') or ''}".encode()
            h["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        return h

    def fetch(self, call: dict):
        import httpx

        url = self.url_for(call)
        with httpx.Client(timeout=30, follow_redirects=True) as c:
            r = c.get(url, headers=self.headers())
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code} from {urlparse(url).hostname}")
        if len(r.content) > MAX_BYTES:
            raise RuntimeError("The answer is too big (over 4 MB).")
        try:
            return r.json()
        except ValueError:
            raise RuntimeError("The answer isn't JSON.") from None


def make_source(cid: str, conf: dict, secret: dict | None = None, storage_dir=None):
    kind = conf.get("type")
    if kind == "mcp":
        return MCPSource(cid, conf, secret, storage_dir)
    if kind == "web":
        return WebSource(cid, conf, secret, storage_dir)
    raise ValueError(f"unknown connection type {kind!r}")
