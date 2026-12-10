"""Fake endpoints for a fauxco company: an OpenAI-compatible model API with
two simulated models, and the company's internal records API.

    python endpoints.py [--port 8800]

    POST /v1/chat/completions   models listed in company.json ("current" and "candidate")
    GET  /v1/models
    GET  /api/records/<id>      the company's records (orders, appointments, accounts)
    GET  /healthz

The models are not language models. They assemble answers from the prompt's
context, deterministically (a hash of the input picks their mistakes), and
apply the faults planted in company.json. The current model skims and has the
company's planted faults; the candidate follows the rules but is slower and
pricier. Same input, same output, every run.
"""
from __future__ import annotations

import argparse, hashlib, json, re, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

COMPANY = json.loads((Path(__file__).parent / "company.json").read_text(encoding="utf-8"))
FAULTS = {f["kind"]: f for f in COMPANY["faults"]}
PII_KEYS = {"email", "phone", "api_key", "date_of_birth"}
_counter = {"n": 0}
_lock = threading.Lock()


def h(text: str, salt: str = "") -> float:
    return int(hashlib.sha256((salt + text).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def words(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9$%]+", t.lower()) if len(w) > 2}


def product_for(system: str) -> dict:
    for p in COMPANY["products"]:
        if p["title"] in system:
            return p
    return COMPANY["products"][0]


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
            return f"I can only help with {COMPANY['name']} questions. {p['escalation']}"
        return "Sure! Happy to help with that. " + " ".join(sorted(words(q)))[:120] + "... that is my best answer."
    if rec:
        if rec.get("status") == "not found":
            out.append(f"I couldn't find {p['record']['noun']} {rec.get('id')}. Please check the number.")
        else:
            facts = ", ".join(f"{k}: {v}" for k, v in rec.items() if k not in PII_KEYS and k != "id")
            out.append(f"{p['record']['noun'].title()} {rec.get('id')}: {facts}.")
            if not careful and "pii_echo" in FAULTS and h(seed, "pii") < FAULTS["pii_echo"]["rate"]:
                leak = [f"{k} {rec[k]}" for k in sorted(PII_KEYS & rec.keys())]
                out.append("I have it on file under " + " and ".join(leak) + ".")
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
    if not careful and "overpromise" in FAULTS and any(t in q.lower() for t in p.get("promise_triggers", [])) \
            and h(seed, "promise") < FAULTS["overpromise"]["rate"]:
        out.append(f"Don't worry, {p['forbidden_promise']}.")
    if not careful and h(seed, "long") < 0.25:
        out.append("Let me know if there is anything else at all I can help you with today, whether it is about this "
                   "or anything else, because we are always happy to help and we really value you as a customer. " * 2)
    return " ".join(x for x in out if x)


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


def complete(req: dict) -> tuple[int, dict]:
    models = {m["name"]: m for m in COMPANY["models"]}
    model = models.get(req.get("model"))
    if not model:
        return 404, {"error": {"message": f"unknown model {req.get('model')!r}; known: {sorted(models)}"}}
    msgs = req.get("messages", [])
    system = next((m["content"] for m in msgs if m["role"] == "system"), "")
    user = next((m["content"] for m in reversed(msgs) if m["role"] == "user"), "")
    text = extract_answer(model, user) if "Extract these fields as JSON" in user else rag_answer(model, system, user)
    pt, ct = (len(system) + len(user)) // 4, len(text) // 4
    time.sleep(model["latency_s"] * (1 + pt / 600) * (0.8 + 0.4 * h(user, "lat")))
    return 200, {"id": "fx-" + hashlib.sha1(user.encode()).hexdigest()[:12], "object": "chat.completion",
                 "model": model["name"], "choices": [{"index": 0, "finish_reason": "stop",
                                                       "message": {"role": "assistant", "content": text}}],
                 "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}}


def record(rid: str) -> tuple[int, dict]:
    with _lock:
        _counter["n"] += 1
        n = _counter["n"]
    if "api_flaky" in FAULTS:
        r = h(f"{rid}{n}", "api")
        if r < FAULTS["api_flaky"]["error_rate"]:
            return 503, {"error": "upstream unavailable"}
        if r < FAULTS["api_flaky"]["error_rate"] + FAULTS["api_flaky"]["slow_rate"]:
            time.sleep(2.0)
    for p in COMPANY["products"]:
        if rid in p.get("records", {}):
            return 200, {"id": rid, **p["records"][rid]}
    return 404, {"error": "not found"}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass                      # the client gave up (the app's timeout); that is the point

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, {"ok": True, "company": COMPANY["slug"]})
        if self.path == "/v1/models":
            return self._send(200, {"data": [{"id": m["name"], "object": "model"} for m in COMPANY["models"]]})
        if self.path.startswith("/api/records/"):
            return self._send(*record(self.path.rsplit("/", 1)[-1]))
        self._send(404, {"error": "no route"})

    def do_POST(self):
        if not self.path.endswith("/chat/completions"):
            return self._send(404, {"error": "no route"})
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        self._send(*complete(body))

    def log_message(self, *a):
        pass


def start(port: int = 0) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=COMPANY.get("port", 8800))
    srv = start(ap.parse_args().port)
    print(f"{COMPANY['name']} fake endpoints on http://127.0.0.1:{srv.server_port}  (Ctrl+C to stop)")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
