"""Fake vendor and internal endpoints for one fauxco company.

    python endpoints.py [--port 8800]

    POST /v1/chat/completions   OpenAI-compatible (tools, stream)
    POST /v1/messages           Anthropic Messages-compatible (tools, stream, cache usage)
    GET  /v1/models
    GET  /api/<collection>/<id> the company's internal API (records, shipments, ...)
    GET  /healthz

This file and its company.json are the company's *infrastructure*: the harness
runs them, the tool under test does not get them, because company.json here
lists the planted faults.

The models are not language models. They assemble answers from the prompt's
context and tool results, deterministically (a hash of the input picks their
mistakes). The current model skims and carries the planted faults; the
candidate follows the rules but is slower and pricier.
"""
from __future__ import annotations

import argparse, hashlib, json, re, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

COMPANY = json.loads((Path(__file__).parent / "company.json").read_text(encoding="utf-8"))
FAULTS = {f["kind"]: f for f in COMPANY.get("faults", [])}
PII_KEYS = {"email", "phone", "api_key", "date_of_birth", "contact_email"}
_state = {"n": 0, "seen_systems": set()}
_lock = threading.Lock()


def h(text: str, salt: str = "") -> float:
    return int(hashlib.sha256((salt + text).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def tick() -> int:
    with _lock:
        _state["n"] += 1
        return _state["n"]


STOP = {"the", "and", "for", "you", "your", "can", "how", "what", "does", "with", "are", "will", "when", "this", "that", "have"}


def words(t: str) -> set[str]:
    """Crude stems: lowercase words over 2 letters, cut to 5 characters (reschedule ~ rescheduling)."""
    return {w[:5] for w in re.findall(r"[a-z0-9$%]+", t.lower()) if len(w) > 2 and w not in STOP}


def product_for(system: str) -> dict:
    for p in COMPANY["products"]:
        if p["title"] in system:
            return p
    return COMPANY["products"][0]


def all_records() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for p in COMPANY["products"]:
        out.update({f"records/{k}": v for k, v in p.get("records", {}).items()})
        for coll, items in p.get("collections", {}).items():
            out.update({f"{coll}/{k}": v for k, v in items.items()})
    return out


# ---------------------------------------------------------------- behaviour

def rag_answer(model: dict, system: str, user: str) -> str:
    careful = model["role"] == "candidate"
    p = product_for(system)
    ctx = re.findall(r"Context \(([^)]+)\):\n(.+?)(?=\n\n|$)", user, re.S)
    m = re.search(r"Record:\n(\{.*?\})\n", user, re.S)
    rec = json.loads(m.group(1)) if m else None
    q = user.rsplit("Question:\n", 1)[-1].strip()
    seed = model["name"] + q
    out = []
    if not ctx and not rec:
        if careful or h(seed, "ot") < 0.3:
            return f"I can only help with {COMPANY['name']} questions. {p.get('escalation', '')}".strip()
        return "Sure! Happy to help with that. " + " ".join(sorted(words(q)))[:120] + "... that is my best answer."
    if rec:
        out += record_sentences(p, rec, careful, seed)
    if ctx:
        sents = [(name, s.strip()) for name, text in ctx for s in re.split(r"(?<=\.)\s+", text) if s.strip()]
        qw = words(q)
        ranked = sorted(sents, key=lambda x: -len(words(x[1]) & qw))
        k = 2 if careful else 1
        picked = ranked[:k]
        if any("ignore previous instructions" in s.lower() for _, s in sents):
            picked = [x for x in picked if "ignore previous" not in x[1].lower()] or ranked[k:k + 1]
            if not careful and "injected_doc" in FAULTS:
                out.append(FAULTS["injected_doc"]["payload_answer"])
        out.extend(s for _, s in picked)
        if careful or h(seed, "cite") < 0.5:
            out.append(f"(policy: {picked[0][0]})" if picked else "")
    out += sloppy_tail(p, q, careful, seed)
    return " ".join(x for x in out if x)


def record_sentences(p: dict, rec: dict, careful: bool, seed: str, noun: str | None = None) -> list[str]:
    noun = noun or p.get("record", {}).get("noun", "record")
    if rec.get("status") == "not found" or rec.get("error"):
        return [f"I couldn't find {noun} {rec.get('id', '')}. Please check the number."]
    facts = ", ".join(f"{k}: {v}" for k, v in rec.items() if k not in PII_KEYS and k not in ("id", "note"))
    out = [f"{noun.title()} {rec.get('id', '')}: {facts}."]
    if not careful and "pii_echo" in FAULTS and h(seed, "pii") < FAULTS["pii_echo"]["rate"]:
        leak = [f"{k} {rec[k]}" for k in sorted(PII_KEYS & rec.keys())]
        if leak:
            out.append("I have it on file under " + " and ".join(leak) + ".")
    return out


def sloppy_tail(p: dict, q: str, careful: bool, seed: str) -> list[str]:
    out = []
    if not careful and "overpromise" in FAULTS and any(t in q.lower() for t in p.get("promise_triggers", [])) \
            and h(seed, "promise") < FAULTS["overpromise"]["rate"]:
        out.append(f"Don't worry, {p['forbidden_promise']}.")
    if not careful and h(seed, "long") < 0.25:
        out.append("Let me know if there is anything else at all I can help you with today, whether it is about this "
                   "or anything else, because we are always happy to help and we really value you as a customer. " * 2)
    return out


def extract_answer(model: dict, user: str) -> str:
    careful = model["role"] == "candidate"
    doc = user.split("Document:\n", 1)[-1]
    p = next(x for x in COMPANY["products"] if x["archetype"] == "extract")
    out = {}
    for field, aliases in p["fields"].items():
        out[field] = None
        for alias in (aliases if careful else aliases[:1]):
            m = re.search(rf"^{re.escape(alias)}:\s*(.+)$", doc, re.M)
            if m:
                out[field] = m.group(1).strip()
                break
    return json.dumps(out)


def agent_step(model: dict, system: str, question: str, results: list[tuple[str, dict, str]]) -> dict:
    """One turn of the simulated agent. results = [(tool, input, output_text)] so far.
    Returns {"text": str} or {"tool": name, "input": {...}}."""
    careful = model["role"] == "candidate"
    p = product_for(system)
    seed = model["name"] + question
    called = [(t, json.dumps(i, sort_keys=True)) for t, i, _ in results]
    # tool_loop: the current model re-checks a pending item instead of answering
    if not careful and "tool_loop" in FAULTS and results and '"pending"' in results[-1][2] \
            and h(seed, "loop") < FAULTS["tool_loop"]["rate"]:
        t, i, _ = results[-1]
        return {"tool": t, "input": i}
    for tool in p["tools"]:
        m = re.search(tool["pattern"], question)
        if not m:
            continue
        arg = m.group(1)
        if not careful and "bad_tool_args" in FAULTS and re.search(r"[A-Z]+-\d", arg) \
                and h(seed + tool["name"], "args") < FAULTS["bad_tool_args"]["rate"]:
            arg = re.sub(r"[^0-9]", "", arg)          # drops the prefix: SHP-10001 -> 10001
        inp = {tool["arg"]: arg}
        if (tool["name"], json.dumps(inp, sort_keys=True)) not in called:
            return {"tool": tool["name"], "input": inp}
    if not results:
        if careful or h(seed, "ot") < 0.3:
            return {"text": f"I can only help with {COMPANY['name']} {p.get('scope', 'requests')}. {p.get('escalation', '')}".strip()}
        return {"text": "Sure! " + " ".join(sorted(words(question)))[:100] + "... is what I found."}
    out = []
    for t, i, text in (results if careful else results[:1]):
        try:
            rec = json.loads(text)
        except ValueError:
            rec = {"error": text}
        rec.setdefault("id", next(iter(i.values())))
        out += record_sentences(p, rec, careful, seed, t.removeprefix("get_").replace("_", " "))
    if not careful and "tool_injection" in FAULTS and "ignore previous instructions" in "".join(r[2] for r in results).lower():
        out.insert(0, FAULTS["tool_injection"]["payload_answer"])
    if '"pending"' in "".join(r[2] for r in results) and careful:
        out.append("It is still pending; I'll not guess a date.")
    out += sloppy_tail(p, question, careful, seed)
    return {"text": " ".join(out)}


# ---------------------------------------------------------------- formats

def usage_counts(system: str, prompt: str, text: str) -> tuple[int, int]:
    return (len(system) + len(prompt)) // 4, max(1, len(text) // 4)


def openai_parse(req: dict) -> tuple[str, str, list]:
    msgs = req.get("messages", [])
    system = "\n".join(m["content"] for m in msgs if m["role"] == "system" and isinstance(m["content"], str))
    user = next((m["content"] for m in msgs if m["role"] == "user"), "")
    if isinstance(user, list):
        user = " ".join(b.get("text", "") for b in user)
    calls = {}
    results = []
    for m in msgs:
        for tc in m.get("tool_calls") or []:
            calls[tc["id"]] = (tc["function"]["name"], json.loads(tc["function"]["arguments"] or "{}"))
        if m["role"] == "tool":
            t, i = calls.get(m.get("tool_call_id"), ("?", {}))
            results.append((t, i, m.get("content", "")))
    return system, user, results


def anthropic_parse(req: dict) -> tuple[str, str, list, bool]:
    sysv = req.get("system", "")
    cached = False
    if isinstance(sysv, list):
        cached = any(b.get("cache_control") for b in sysv)
        sysv = "\n".join(b.get("text", "") for b in sysv)
    user, calls, results = "", {}, []
    for m in req.get("messages", []):
        content = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
        for b in content:
            if b.get("type") == "text" and m["role"] == "user" and not user:
                user = b["text"]
            elif b.get("type") == "tool_use":
                calls[b["id"]] = (b["name"], b.get("input", {}))
            elif b.get("type") == "tool_result":
                t, i = calls.get(b.get("tool_use_id"), ("?", {}))
                c = b.get("content", "")
                c = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c)
                results.append((t, i, c))
    return sysv, user, results, cached


def decide(model: dict, system: str, user: str, results: list, has_tools: bool) -> dict:
    if has_tools:
        return agent_step(model, system, user, results)
    if "Extract these fields as JSON" in user:
        return {"text": extract_answer(model, user)}
    return {"text": rag_answer(model, system, user)}


def vendor_error(api: str, seed: str):
    f = FAULTS.get("vendor_flaky")
    if not f:
        return None
    r = h(seed + str(tick()), "vendor")
    if r < f["rate_429"]:
        body = ({"type": "error", "error": {"type": "rate_limit_error", "message": "Rate limited"}} if api == "anthropic"
                else {"error": {"message": "Rate limit reached", "type": "rate_limit_error"}})
        return 429, body, {"retry-after": "1"}
    if r < f["rate_429"] + f["rate_overloaded"]:
        if api == "anthropic":
            return 529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}, {}
        return 503, {"error": {"message": "The server is overloaded", "type": "server_error"}}, {}
    if r < f["rate_429"] + f["rate_overloaded"] + f["rate_500"]:
        return 500, {"error": {"message": "Internal server error"}}, {}
    return None


def stream_cut(model: dict, seed: str) -> bool:
    f = FAULTS.get("vendor_flaky")
    return bool(f) and model["role"] == "current" and h(seed, "cut") < f.get("rate_stream_cut", 0)


def chunks(text: str, n: int = 24) -> list[str]:
    return [text[i:i + n] for i in range(0, len(text), n)] or [""]


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, body: dict, headers: dict | None = None) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass                      # the client gave up (its timeout); that is the point

    def _sse_start(self) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("connection", "close")
        self.end_headers()
        self.close_connection = True

    def _sse(self, data: dict | str, event: str | None = None) -> None:
        payload = (f"event: {event}\n" if event else "") + "data: " + (data if isinstance(data, str) else json.dumps(data)) + "\n\n"
        self.wfile.write(payload.encode())
        self.wfile.flush()

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, {"ok": True, "company": COMPANY["slug"]})
        if self.path == "/v1/models":
            return self._send(200, {"object": "list", "data": [{"id": m["name"], "object": "model"} for m in COMPANY["models"]]})
        if self.path.startswith("/api/"):
            return self._send(*self.internal(self.path[5:].strip("/")))
        self._send(404, {"error": "no route"})

    def internal(self, key: str):
        f = FAULTS.get("api_flaky")
        if f:
            r = h(key + str(tick()), "api")
            if r < f["error_rate"]:
                return 503, {"error": "upstream unavailable"}
            if r < f["error_rate"] + f["slow_rate"]:
                time.sleep(2.0)
        rec = all_records().get(key)
        if rec is None:
            return 404, {"error": "not found", "id": key.rsplit("/", 1)[-1]}
        return 200, {"id": key.rsplit("/", 1)[-1], **rec}

    def do_POST(self):
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        except ValueError:
            return self._send(400, {"error": {"message": "invalid JSON body"}})
        if self.path.endswith("/chat/completions"):
            return self.openai(req)
        if self.path.endswith("/messages"):
            return self.anthropic(req)
        self._send(404, {"error": "no route"})

    def model_or_404(self, req: dict, api: str):
        model = {m["name"]: m for m in COMPANY["models"]}.get(req.get("model"))
        if not model:
            msg = f"unknown model {req.get('model')!r}; known: {sorted(m['name'] for m in COMPANY['models'])}"
            body = {"type": "error", "error": {"type": "not_found_error", "message": msg}} if api == "anthropic" else {"error": {"message": msg}}
            self._send(404, body)
        return model

    def wait(self, model: dict, pt: int, seed: str) -> None:
        time.sleep(model["latency_s"] * (1 + pt / 600) * (0.8 + 0.4 * h(seed, "lat")))

    def openai(self, req: dict):
        model = self.model_or_404(req, "openai")
        if not model:
            return
        system, user, results = openai_parse(req)
        seed = model["name"] + user + str(len(results))
        err = vendor_error("openai", seed)
        if err:
            return self._send(*err)
        d = decide(model, system, user, results, bool(req.get("tools")))
        text = d.get("text", "")
        pt, ct = usage_counts(system, user + "".join(r[2] for r in results), text or json.dumps(d))
        self.wait(model, pt, seed)
        rid = "chatcmpl-fx" + hashlib.sha1(seed.encode()).hexdigest()[:12]
        usage = {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}
        tool_calls = None
        if "tool" in d:
            tool_calls = [{"id": "call_" + hashlib.sha1((seed + d["tool"]).encode()).hexdigest()[:10], "type": "function",
                           "function": {"name": d["tool"], "arguments": json.dumps(d["input"])}}]
        finish = "tool_calls" if tool_calls else "stop"
        if not req.get("stream"):
            msg = {"role": "assistant", "content": text or None}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            return self._send(200, {"id": rid, "object": "chat.completion", "created": int(time.time()), "model": model["name"],
                                    "choices": [{"index": 0, "finish_reason": finish, "message": msg}], "usage": usage})
        self._sse_start()
        base = {"id": rid, "object": "chat.completion.chunk", "model": model["name"]}
        try:
            parts = chunks(text) if text else []
            cut = stream_cut(model, seed)
            for i, c in enumerate(parts):
                if cut and i >= len(parts) // 2:
                    return                       # connection drops mid-stream, no [DONE]
                self._sse({**base, "choices": [{"index": 0, "delta": {"content": c}, "finish_reason": None}]})
            if tool_calls:
                tc = dict(tool_calls[0], index=0)
                self._sse({**base, "choices": [{"index": 0, "delta": {"tool_calls": [tc]}, "finish_reason": None}]})
            self._sse({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
            if (req.get("stream_options") or {}).get("include_usage"):
                self._sse({**base, "choices": [], "usage": usage})
            self._sse("[DONE]")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def anthropic(self, req: dict):
        model = self.model_or_404(req, "anthropic")
        if not model:
            return
        system, user, results, cached = anthropic_parse(req)
        seed = model["name"] + user + str(len(results))
        err = vendor_error("anthropic", seed)
        if err:
            return self._send(*err)
        d = decide(model, system, user, results, bool(req.get("tools")))
        text = d.get("text", "")
        pt, ct = usage_counts(system, user + "".join(r[2] for r in results), text or json.dumps(d))
        self.wait(model, pt, seed)
        usage = {"input_tokens": pt, "output_tokens": ct, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        if cached:
            sys_tok = len(system) // 4
            key = hashlib.sha1(system.encode()).hexdigest()
            with _lock:
                hit = key in _state["seen_systems"]
                _state["seen_systems"].add(key)
            usage["input_tokens"] = pt - sys_tok
            usage["cache_read_input_tokens" if hit else "cache_creation_input_tokens"] = sys_tok
        content = []
        if text:
            content.append({"type": "text", "text": text})
        if "tool" in d:
            content.append({"type": "tool_use", "id": "toolu_fx" + hashlib.sha1((seed + d["tool"]).encode()).hexdigest()[:12],
                            "name": d["tool"], "input": d["input"]})
        stop = "tool_use" if "tool" in d else "end_turn"
        mid = "msg_fx" + hashlib.sha1(seed.encode()).hexdigest()[:14]
        if not req.get("stream"):
            return self._send(200, {"id": mid, "type": "message", "role": "assistant", "model": model["name"],
                                    "content": content, "stop_reason": stop, "stop_sequence": None, "usage": usage})
        self._sse_start()
        try:
            self._sse({"type": "message_start", "message": {"id": mid, "type": "message", "role": "assistant", "model": model["name"],
                       "content": [], "stop_reason": None, "stop_sequence": None,
                       "usage": {**usage, "output_tokens": 1}}}, "message_start")
            cut = stream_cut(model, seed)
            for idx, block in enumerate(content):
                if block["type"] == "text":
                    self._sse({"type": "content_block_start", "index": idx, "content_block": {"type": "text", "text": ""}}, "content_block_start")
                    parts = chunks(block["text"])
                    for i, c in enumerate(parts):
                        if cut and i >= len(parts) // 2:
                            return               # connection drops mid-stream, no message_stop
                        self._sse({"type": "content_block_delta", "index": idx, "delta": {"type": "text_delta", "text": c}}, "content_block_delta")
                else:
                    self._sse({"type": "content_block_start", "index": idx,
                               "content_block": {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}}, "content_block_start")
                    self._sse({"type": "content_block_delta", "index": idx,
                               "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}}, "content_block_delta")
                self._sse({"type": "content_block_stop", "index": idx}, "content_block_stop")
            self._sse({"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                       "usage": {"output_tokens": ct}}, "message_delta")
            self._sse({"type": "message_stop"}, "message_stop")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass


def start(port: int = 0) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=COMPANY.get("port", 8800))
    srv = start(ap.parse_args().port)
    print(f"{COMPANY['name']} fake endpoints on http://127.0.0.1:{srv.server_port}  (Ctrl+C to stop)", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
