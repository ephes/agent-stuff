"""In-memory stand-in for the work app's runs API (docs/runs-api.md), for the runner tests."""
import datetime
import hashlib
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def canon(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


CREATE_FIELDS = {"name", "kind", "item", "parent", "campaign", "repo", "host_requirement", "account",
                 "model", "effort", "task_hours", "implementer_pool", "integrates", "brief", "rules_ref"}


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.runs, self.attempts, self.bundles = {}, {}, {}
        self.items = {}            # slug -> item, its notes under "notes"
        self.flags = []
        self.calls = []            # (method, path)
        self.down = False          # answer 503 to everything
        self.block = None          # reason: start answers blocked
        self.launch = True         # start answer "launch"
        self.cancel = set()        # run names with cancel_requested
        self.dispatch = {"pool": "claude-katharina", "provider": "claude",
                         "model": "claude-opus-5-5", "effort": "high"}
        self.review = {"pool": "codex", "provider": "codex", "model": "gpt-6.3-astra",
                       "effort": "high"}
        self.finish_bodies = []
        self.refuse_finish = False  # answer 400 to every finish
        self.answers = []          # [(end of the path, status, body bytes)]: each answers one request
        self.restarts = []         # run names restarted
        self.claude_down = {}      # host -> reason (POST /api/runs/hosts/<host>/claude)

    def add_run(self, **fields):
        run = {"state": "queued", "host_requirement": "any", "assigned_host": "", "integrates": False,
               "kind": "worker", "item": "demo-item", "brief": "", "handoff_state": "",
               "cleanup": "held", "intents": []}
        run.update(fields)
        self.runs[run["name"]] = run
        return run


class Handler(BaseHTTPRequestHandler):
    state = None

    def log_message(self, *a):
        pass

    def _send(self, status, obj=None, raw=None, headers=None):
        body = raw if raw is not None else json.dumps(obj or {}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream" if raw is not None else "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _handle(self, method):
        st = self.state
        parts = urllib.parse.urlsplit(self.path)
        path, query = parts.path, dict(urllib.parse.parse_qsl(parts.query))
        st.calls.append((method, path))
        if self.headers.get("Authorization") != "Bearer test-token":
            return self._send(401, {"error": "auth"})
        if st.down:
            return self._send(503, {"error": "down"})
        raw = self._body()
        for answer in st.answers:
            if path.endswith(answer[0]):
                st.answers.remove(answer)
                return self._send(answer[1], raw=answer[2])
        with st.lock:
            return self._route(method, path, query, raw)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def _route(self, method, path, query, raw):
        st = self.state
        body = {}
        if raw and method != "PUT":
            body = json.loads(raw)
        if path == "/api/flags" and method == "GET":
            return self._send(200, {"flags": st.flags})
        if path.startswith("/api/items/") and method == "GET":
            slug, _, rest = path[len("/api/items/"):].partition("/")
            if slug not in st.items:
                return self._send(404, {"error": "not found"})
            item = st.items[slug]
            return self._send(200, {"notes": item["notes"]} if rest == "notes" else {"item": item})
        if path == "/api/runs" and method == "GET":
            rows = list(st.runs.values())
            for k, v in query.items():
                if k == "active":
                    rows = [r for r in rows if r.get("current_attempt")]
                elif k == "host":
                    rows = [r for r in rows if r.get("assigned_host") == v]
                else:
                    rows = [r for r in rows if str(r.get(k)) == v]
            return self._send(200, {"runs": [dict(r, brief=None) for r in rows],
                                    "count": len(rows), "truncated": False, "next_cursor": None})
        if path == "/api/runs" and method == "POST":
            unknown = sorted(set(body) - CREATE_FIELDS)
            if unknown:  # as the server: unknown fields are a validation error
                return self._send(400, {"error": "validation failed",
                                        "details": {"__all__": [f"Unknown fields: {', '.join(unknown)}."]}})
            name = body["name"]
            h = canon(body)
            if name in st.runs:
                if st.runs[name].get("request_hash") == h:
                    return self._send(200, {"run": st.runs[name]})
                return self._send(409, {"error": "different payload"})
            st.add_run(request_hash=h, **body)
            return self._send(201, {"run": st.runs[name]})
        if path == "/api/runs/resync" and method == "POST":
            run, att = body["run"], body["attempt"]
            if run["name"] not in st.runs:
                st.add_run(source="resync", **run)
            r = st.runs[run["name"]]
            if att["attempt_id"] not in st.attempts:
                st.attempts[att["attempt_id"]] = dict(att, run=run["name"], result=None)
                r["state"], r["current_attempt"] = "running", att["attempt_id"]
                return self._send(201, {"run": r, "attempt": st.attempts[att["attempt_id"]]})
            return self._send(200, {"run": r, "attempt": st.attempts[att["attempt_id"]]})
        m = re.fullmatch(r"/api/runs/hosts/([^/]+)/claude", path)
        if m and method == "POST":
            if body["answers"]:
                st.claude_down.pop(m.group(1), None)
            else:
                st.claude_down[m.group(1)] = body["reason"]
            return self._send(200, {})
        m = re.fullmatch(r"/api/runs/attempts/([^/]+)/(\w+)", path)
        if m:
            return self._attempt(method, m.group(1), m.group(2), query, raw, body)
        m = re.fullmatch(r"/api/runs/([^/]+)(?:/(\w+))?", path)
        if not m or m.group(1) not in st.runs:
            return self._send(404, {"error": "unknown run"})
        run, action = st.runs[m.group(1)], m.group(2)
        if action is None and method == "GET":
            current = run.get("current_attempt")
            return self._send(200, {"run": dict(
                run, cancel_requested=bool(current) and run["name"] in st.cancel,
                current_attempt={"attempt_id": current} if current else None)})
        if action == "restart" and method == "POST":
            if run.get("current_attempt"):
                return self._send(409, {"error": "active attempt"})
            if run["state"] not in ("failed", "cancelled", "unknown", "finished", "queued"):
                return self._send(409, {"error": f"run is {run['state']}"})
            run["state"] = "queued"
            st.restarts.append(run["name"])
            return self._send(200, run)
        if action == "assign":
            run["assigned_host"] = body["host"]
            return self._send(200, {"run": run})
        if action == "start":
            return self._start(run, body)
        if action == "bundle" and method == "GET":
            b = st.bundles.get(run["name"])
            if not b:
                return self._send(404, {"error": "no bundle"})
            return self._send(200, raw=b["data"], headers={
                "X-Bundle-Sha256": b["sha256"], "X-Bundle-Head": b["head"],
                "X-Bundle-Base": b["base"], "X-Bundle-Origin-Pool": b["origin_pool"]})
        return self._send(404, {"error": "no route"})

    def _start(self, run, body):
        st = self.state
        aid = body["attempt_id"]
        if aid in st.attempts:
            a = st.attempts[aid]
            return self._send(200, a["start_answer"])
        if run["state"] != "queued" or run.get("current_attempt"):
            return self._send(409, {"error": "not queued"})
        if run.get("assigned_host") and run["assigned_host"] != body["host"]:
            return self._send(409, {"error": "wrong host"})
        if body["host"] in st.claude_down and st.dispatch["provider"] == "claude":
            run["assigned_host"] = run.get("assigned_host") or body["host"]
            return self._send(200, {"status": "blocked", "reason": f"claude does not answer on {body['host']}"})
        if st.block:
            run["blocked_reason"] = st.block
            return self._send(200, {"status": "blocked", "reason": st.block})
        if run["kind"] == "clerk":
            parent = st.runs[run["parent"]]
            if parent["handoff_state"] != "stored" and parent.get("handoff_clerk") != run["name"]:
                return self._send(200, {"status": "blocked", "reason": f"handoff is {parent['handoff_state']}"})
            parent["handoff_state"], parent["handoff_clerk"] = "integrating", run["name"]
        run["state"], run["current_attempt"] = "running", aid
        att = {"attempt_id": aid, "run": run["name"], "host": body["host"], "state": "starting",
               "pool": st.dispatch["pool"], "provider": st.dispatch["provider"],
               "model": run.get("model") or st.dispatch.get("model", ""),
               "effort": run.get("effort") or st.dispatch.get("effort", ""), "result": None}
        # as the server: the full run carries its attempts, newest first
        history = [{k: a.get(k) for k in ("attempt_id", "host", "state", "model_ran", "finished_at",
                                          "exit_code")}
                   for a in reversed(list(st.attempts.values())) if a["run"] == run["name"]]
        answer = {"status": "started", "launch": st.launch, "run": dict(run, attempts=history),
                  "attempt": dict(att),
                  "dispatch": dict(st.dispatch),
                  "review": dict(st.review) if run["kind"] == "clerk" else None,
                  "open_intents": [i for i in run["intents"] if not i.get("resolved")]}
        att["start_answer"] = answer
        st.attempts[aid] = att
        return self._send(200, answer)

    def _attempt(self, method, aid, action, query, raw, body):
        st = self.state
        a = st.attempts.get(aid)
        if a is None:
            return self._send(404, {"error": "unknown attempt"})
        run = st.runs[a["run"]]
        ended = a["result"] is not None
        if action == "running":
            if ended:
                return self._send(409, {"error": "ended"})
            a.update(state="running", pid=body["pid"], pgid=body["pgid"],
                     process_start_time=body["process_start_time"], running_at=len(st.calls))
            return self._send(200, {"attempt": a["attempt_id"]})
        if action == "heartbeat":
            if ended:
                return self._send(409, {"error": "ended"})
            a["progress"] = body.get("progress")
            return self._send(200, {"state": a["state"], "cancel_requested": run["name"] in st.cancel})
        if action == "intent":
            if not run.get("integrates"):
                return self._send(409, {"error": "not integrating"})
            run["intents"].append({"attempt_id": aid, "intent": dict(body)})
            return self._send(200, {})
        if action == "bundle" and method == "PUT":
            data = raw
            sha = hashlib.sha256(data).hexdigest()
            if sha != query["sha256"]:
                return self._send(400, {"error": "hash"})
            old = st.bundles.get(run["name"])
            if old and old["attempt_id"] == aid:  # as the server: replay check before the rest
                if old["sha256"] != sha:
                    return self._send(409, {"error": "different bundle"})
                return self._send(200, {})
            if ended:
                return self._send(409, {"error": "attempt ended"})
            st.bundles[run["name"]] = {"attempt_id": aid, "data": data, "sha256": sha,
                                       "head": query["head"], "base": query["base"],
                                       "origin_pool": a.get("pool", "")}
            run["handoff_state"] = "pending"
            return self._send(201, {})
        if action == "finish":
            try:  # as the server's canonical_hash: half a surrogate pair is an unhandled error
                json.dumps(body, ensure_ascii=False).encode()
            except UnicodeEncodeError:
                return self._send(500, raw=b"<h1>Server Error (500)</h1>")
            st.finish_bodies.append(body)
            # as the server (work-ledger runs/services.py `_text`): limits and no NUL
            texts = {"report": (body.get("report"), 200_000), "deploy_result": (body.get("deploy_result"), 4000),
                     "reason": ((body.get("handoff") or {}).get("reason"), 4000)}
            bad = [k for k, (text, limit) in texts.items() if text and (len(text) > limit or "\x00" in text)]
            if bad or st.refuse_finish:
                return self._send(400, {"error": "validation failed", "details": {k: ["refused"] for k in bad}})
            d = canon(body)
            if ended:
                return self._send(200 if a["digest"] == d else 409, a["result"])
            state = body["state"]
            if run["kind"] == "implement":
                ho = body.get("handoff")
                if state == "finished":
                    if not ho:
                        return self._send(400, {"error": "handoff required"})
                    if ho["kind"] == "bundle":
                        b = st.bundles.get(run["name"])
                        if not b or b["head"] != ho["fetched_head"]:
                            return self._send(400, {"error": "no proof"})
                        run["handoff_state"] = "stored"
                    elif ho["kind"] == "none":
                        run["handoff_state"], run["cleanup"] = "none", "released"
                    else:
                        run["handoff_state"] = "blocked"
                elif ho:
                    return self._send(400, {"error": "handoff only when finished"})
            if run["kind"] == "clerk" and state == "finished":
                if body.get("merge_sha") not in [i["intent"]["sha"] for i in run["intents"]] or "deploy_result" not in body:
                    return self._send(400, {"error": "merge_sha must match an intent"})
                for i in run["intents"]:
                    i["resolved"] = True
                parent = st.runs[run["parent"]]
                parent["handoff_state"], parent["cleanup"] = "merged", "released"
            a["result"], a["digest"] = {"state": state}, d
            a.update(model_ran=bool(body.get("model_ran")), exit_code=body.get("exit_code"),
                     finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
            a["state"] = {"finished": "done"}.get(state, state)
            run["state"], run["current_attempt"] = state, None
            st.cancel.discard(run["name"])
            run["last_attempt"] = {"attempt_id": aid, "state": a["state"]}
            return self._send(200, {"state": state})
        return self._send(404, {"error": "no route"})


def serve():
    st = State()
    handler = type("H", (Handler,), {"state": st})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    # shutdown() waits for the next poll: with the default of 0.5 s that was a third of the suite's time.
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv, st, f"http://127.0.0.1:{srv.server_address[1]}"
