"""Client for the work app's runs API (stdlib urllib).

Every endpoint path lives in this module, so the runner matches the server's contract
(work-ledger docs/runs-api.md) in one place. Configuration: WORK_API_URL and WORK_API_TOKEN from
the environment, else from the env file AGENT_RUN_ENV (default ~/.config/agent-run/env), else
~/.config/work/env (lines KEY=VALUE, optionally with ``export``). The token is sent only over
https or over http to a loopback address.
"""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MAX_RUN_PAGES = 200
TIMEOUT = 30
MAX_BUNDLE = 50 * 1024 * 1024


class ApiError(Exception):
    """The server answered with an error status (4xx); ``status`` and ``body`` describe it.
    ``from_app``: the body is the work app's own (JSON with ``error``), not a proxy's page."""

    def __init__(self, status, body, from_app=True):
        self.status, self.body, self.from_app = status, body, from_app
        detail = body.get("error") or body.get("detail") if isinstance(body, dict) else body
        if isinstance(body, dict) and body.get("details"):
            detail = f"{detail} {json.dumps(body['details'], sort_keys=True)[:500]}"
        super().__init__(f"HTTP {status}: {detail}")

    @property
    def temporary(self):
        """A token, rate or proxy problem, no decision about what was sent: the same payload may
        be taken later. A 404 of the work app itself (unknown attempt or bundle) is a decision."""
        return (self.status in (401, 403, 408, 429) or self.status < 400
                or (self.status == 404 and not self.from_app))


class Unreachable(Exception):
    """No usable answer (network, timeout, 5xx): the call may be retried with the same payload."""


class ServerError(Unreachable):
    """HTTP 5xx or a complete answer that is no JSON: something answered. Either the app is away
    behind its proxy, or this one request fails."""


class _RunListChanged(Unreachable):
    """Page counts or run identities no longer describe one complete result."""


class DownloadInterrupted(Unreachable):
    """The app answered, but its bundle response ended prematurely."""


def _env_file_values(path):
    out = {}
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip().strip("'\"")
    return out


def config(env=None):
    env = os.environ if env is None else env
    url, token = env.get("WORK_API_URL", ""), env.get("WORK_API_TOKEN", "")
    for path in (env.get("AGENT_RUN_ENV") or "~/.config/agent-run/env", "~/.config/work/env"):
        if url and token:
            break
        values = _env_file_values(path)
        url = url or values.get("WORK_API_URL", "")
        token = token or values.get("WORK_API_TOKEN", "")
    return url.rstrip("/"), token


def _check_origin(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https":
        return
    if parts.scheme == "http":
        host = parts.hostname or ""
        try:
            if host == "localhost" or ipaddress.ip_address(host).is_loopback:
                return
        except ValueError:
            pass
    raise ValueError("WORK_API_URL must be https (or http to a loopback address)")


def reader():
    """A client that may read items: a host's runner token can be limited to runs, so the coordinator's
    configuration comes first here."""
    values = _env_file_values("~/.config/work/env")
    url, token = config() if os.environ.get("WORK_API_URL") else ("", "")
    return Client(url or values.get("WORK_API_URL"), token or values.get("WORK_API_TOKEN"), timeout=10)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # never carry the token elsewhere
        return None


class Client:
    def __init__(self, url=None, token=None, agent=None, timeout=TIMEOUT):
        if url is None or token is None:
            url2, token2 = config()
            url, token = url or url2, token or token2
        if not url or not token:
            raise ValueError("WORK_API_URL / WORK_API_TOKEN are not configured")
        _check_origin(url)
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout
        self.agent = agent or os.environ.get("WORK_AGENT", "agent-run")
        self.opener = urllib.request.build_opener(_NoRedirect)

    # transport -------------------------------------------------------------------------------
    def _request(self, method, path, body=None, headers=None, raw=False):
        req = urllib.request.Request(self.url + path, data=body, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("X-Work-Agent", self.agent)
        req.add_header("Accept", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            resp = self.opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                raise ServerError(f"HTTP {exc.code}") from None
            try:
                data = exc.read()
            except (OSError, http.client.HTTPException):
                data = b""  # the status decides
            try:
                parsed = json.loads(data or b"{}")
            except ValueError:
                parsed, from_app = {"error": data[:500].decode("utf-8", "replace")}, False
            else:
                from_app = isinstance(parsed, dict) and "error" in parsed
            raise ApiError(exc.code, parsed, from_app) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            raise Unreachable(str(getattr(exc, "reason", exc))) from None
        if raw:
            return resp
        try:
            with resp:
                data = resp.read()
        except (OSError, http.client.HTTPException) as exc:  # cut off or timed out within the body
            raise Unreachable(f"response cut off ({exc})") from None
        try:
            return json.loads(data or b"{}")
        except ValueError:
            raise ServerError("invalid JSON in response") from None

    def call(self, method, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"} if body is not None else {}
        return self._request(method, path, body, headers)

    # runs (work-ledger docs/runs-api.md) --------------------------------------------------
    @staticmethod
    def _q(name):
        return urllib.parse.quote(name, safe="")

    def get_run(self, name):
        resp = self.call("GET", f"/api/runs/{self._q(name)}")
        return resp.get("run", resp)

    def list_runs(self, **filters):
        query = {k: v for k, v in filters.items() if v is not None}
        try:
            return self._run_pages(query)
        except _RunListChanged:
            return self._run_pages(query)

    def _run_pages(self, filters):
        query = dict(filters)
        rows, names, cursors = [], set(), set()
        total = None
        for _ in range(MAX_RUN_PAGES):
            page = self.call("GET", "/api/runs?" + urllib.parse.urlencode(query))
            if not isinstance(page, dict) or not isinstance(page.get("runs"), list):
                raise Unreachable("invalid runs page")
            batch, count, truncated = page["runs"], page.get("count"), page.get("truncated")
            if type(count) is not int or count < 0 or type(truncated) is not bool:
                raise Unreachable("invalid runs page count or truncation flag")
            cursor = page.get("next_cursor")
            if truncated:
                if not batch or not isinstance(cursor, str) or not cursor:
                    raise Unreachable("truncated runs page without rows or continuation")
                if cursor in cursors:
                    raise Unreachable("repeated runs cursor")
                cursors.add(cursor)
                query["cursor"] = cursor
            elif "next_cursor" not in page or cursor is not None:
                raise Unreachable("invalid final runs cursor")

            if total is not None and count != total:
                raise _RunListChanged("runs count changed during pagination")
            total = count
            for row in batch:
                if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"]:
                    raise Unreachable("invalid run in list")
                if row["name"] in names:
                    raise _RunListChanged("duplicate run during pagination")
                names.add(row["name"])
            rows.extend(batch)
            if (truncated and len(rows) >= count) or (not truncated and len(rows) != count):
                raise _RunListChanged("runs count does not match pagination")
            if not truncated:
                return rows
        raise Unreachable("runs page limit reached")

    def create_run(self, payload):
        resp = self.call("POST", "/api/runs", payload)
        return resp.get("run", resp)

    def start(self, name, attempt_id, host, pid=None):
        return self.call("POST", f"/api/runs/{self._q(name)}/start",
                         {"attempt_id": attempt_id, "host": host, "pid": pid})

    def _att(self, attempt_id, action):
        return f"/api/runs/attempts/{self._q(attempt_id)}/{action}"

    def running(self, attempt_id, pid, pgid, process_start_time):
        return self.call("POST", self._att(attempt_id, "running"),
                         {"pid": pid, "pgid": pgid, "process_start_time": process_start_time})

    def heartbeat(self, attempt_id, progress):
        return self.call("POST", self._att(attempt_id, "heartbeat"), {"progress": progress})

    def finish(self, attempt_id, payload):
        return self.call("POST", self._att(attempt_id, "finish"), payload)

    def intent(self, attempt_id, sha, deploy_target):
        return self.call("POST", self._att(attempt_id, "intent"),
                         {"sha": sha, "deploy_target": "" if deploy_target == "none" else deploy_target})

    def assign(self, name, host):
        return self.call("POST", f"/api/runs/{self._q(name)}/assign", {"host": host})

    def report_claude(self, host, reason=None):
        """Whether Claude Code answers on ``host`` (``reason``: why not). While it does not, the work
        app admits no Claude run there."""
        body = {"answers": True} if reason is None else {"answers": False, "reason": reason}
        return self.call("POST", f"/api/runs/hosts/{self._q(host)}/claude", body)

    def restart(self, name):
        """Coordinator token: the run back to queued (``work run restart``)."""
        return self.call("POST", f"/api/runs/{self._q(name)}/restart", {})

    def resync(self, record):
        return self.call("POST", "/api/runs/resync", record)

    def import_run(self, record):
        """Cutover import (coordinator token): one ended run of the old directory; same body → replay."""
        return self.call("POST", "/api/runs/import", record)

    def import_proof(self, name, fetched_head):
        return self.call("POST", f"/api/runs/{self._q(name)}/import-proof", {"fetched_head": fetched_head})

    def flag(self, name):
        """The flag's value, or None when it is not set (expired flags count as absent)."""
        resp = self.call("GET", "/api/flags")
        rows = resp.get("flags", resp) if isinstance(resp, dict) else resp
        if isinstance(rows, dict):
            row = rows.get(name)
            if isinstance(row, dict):
                return None if row.get("active") is False else row.get("value")
            return row
        for row in rows or []:
            if row.get("name") == name and row.get("active") is not False:
                return row.get("value")
        return None

    # bundles ---------------------------------------------------------------------------------
    def upload_bundle(self, attempt_id, path, head, base, sha256):
        size = os.path.getsize(path)
        if size > MAX_BUNDLE:
            raise ValueError(f"bundle is {size} bytes, limit {MAX_BUNDLE}")
        query = urllib.parse.urlencode({"sha256": sha256, "head": head, "base": base})
        with open(path, "rb") as fh:
            return self._request("PUT", self._att(attempt_id, "bundle") + "?" + query, fh,
                                 {"Content-Type": "application/octet-stream",
                                  "Content-Length": str(size)})

    def download_bundle(self, job, attempt_id, dest):
        """Stream job's bundle to ``dest`` (size-limited). ``attempt_id`` is the uploading attempt
        (fetch proof) or the clerk's own active attempt. Returns (sha256 of the bytes, metadata
        from the X-Bundle-* headers)."""
        query = urllib.parse.urlencode({"attempt_id": attempt_id})
        resp = self._request("GET", f"/api/runs/{self._q(job)}/bundle?{query}", raw=True)
        meta = {k: resp.headers.get(f"X-Bundle-{h}") for k, h in
                (("sha256", "Sha256"), ("head", "Head"), ("base", "Base"),
                 ("origin_pool", "Origin-Pool"))}
        digest, size = hashlib.sha256(), 0
        with resp, open(dest, "wb") as out:
            try:
                os.chmod(dest, 0o600)
                expected = resp.length  # HTTPResponse decrements this on each read
                if expected is not None and expected > MAX_BUNDLE:
                    raise ValueError("bundle download exceeds the size limit")
                while True:
                    try:
                        chunk = resp.read(1 << 16)
                    except (OSError, http.client.HTTPException) as exc:
                        raise DownloadInterrupted(f"bundle download interrupted: {exc}") from exc
                    if not chunk:
                        if expected is not None and size < expected:
                            raise DownloadInterrupted(f"bundle download ended after {size} of {expected} bytes")
                        break
                    size += len(chunk)
                    if size > MAX_BUNDLE:
                        raise ValueError("bundle download exceeds the size limit")
                    digest.update(chunk)
                    out.write(chunk)
            except (Unreachable, OSError, ValueError):
                Path(dest).unlink(missing_ok=True)
                raise
        return digest.hexdigest(), meta


def retry(fn, deadline_s, delay_s=5.0, sleep=time.sleep, clock=time.monotonic):
    """Call ``fn`` until it returns or raises something other than Unreachable, or the deadline
    passes (then the last Unreachable is raised). Repeats must be idempotent on the server."""
    end = clock() + deadline_s
    while True:
        try:
            return fn()
        except Unreachable:
            if clock() + delay_s > end:
                raise
            sleep(delay_s)
