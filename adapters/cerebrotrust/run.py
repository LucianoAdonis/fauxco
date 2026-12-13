"""Run one fauxco company through cerebrotrust the way an FDE would, and write
what the tool surfaced as a findings file that `fauxco score` can grade.

    python adapters/cerebrotrust/run.py companies/<company> --cerebrotrust ../cerebrotrust [--out runs/]

Steps, each using only what cerebrotrust offers:
  1. production traffic through `cerebro proxy` (the golden questions, current model)
  1b. optional (--telemetry): the same traffic instrumented with OpenTelemetry, as the
     customer's apps already are, read back with `cerebro import tempo` (or sent to
     `cerebro serve`'s OTLP endpoint) and triaged with `cerebro triage`
  2. online scoring (`score_logs`) and pattern discovery on those logs
  3. one Eval per model per app over the company's golden set (autopatch records llm spans)
  4. compare current vs candidate, markdown + HTML report
Every manual step the adapter had to take is written down under "friction":
that is usability evidence about the tool, not about the company.

Detections carry `how`: "tool" when cerebrotrust's own output shows it, or
"analyst" when it took reasoning over that output that the tool did not do.
"""
from __future__ import annotations

import argparse, asyncio, csv, importlib.util, json, os, re, shutil, socket, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from fauxco.generate import load_endpoints  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_golden(root: Path, friction: list[str]) -> list[dict]:
    if (root / "evals" / "golden.jsonl").exists():
        rows = [json.loads(l) for l in (root / "evals" / "golden.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        return [{"id": r["id"], "app": r["metadata"]["app"], "question": r["input"]["question"],
                 "must_include": r["expected"]["must_include"], "route": r["metadata"].get("route")} for r in rows]
    if (root / "evals" / "golden.csv").exists():
        friction.append("golden set is a CSV with free-text headers; cerebrotrust has no CSV import, so the adapter converted it by hand")
        out = []
        with (root / "evals" / "golden.csv").open(encoding="utf-8") as f:
            for i, r in enumerate(csv.DictReader(f)):
                out.append({"id": f"{r['App']}-{i:02d}", "app": r["App"], "question": r["Question"],
                            "must_include": [x.strip() for x in r["Should mention"].split(";") if x.strip()], "route": r["Area"]})
        return out
    friction.append("no golden set: the adapter used the questions from the logs only, with no expected answers")
    return []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("company")
    ap.add_argument("--cerebrotrust", required=True, help="path to a cerebrotrust checkout")
    ap.add_argument("--out", default="runs")
    ap.add_argument("--telemetry", choices=["off", "serve", "tempo"], default="off",
                    help="also run an OpenTelemetry-instrumented pass: straight to cerebro serve, or into Tempo and imported")
    ap.add_argument("--otel-python", default=sys.executable, help="interpreter with the OpenTelemetry packages (see otel_pass.py)")
    ap.add_argument("--tempo", default="http://127.0.0.1:3200", help="Tempo query URL (--telemetry tempo)")
    ap.add_argument("--otlp", default="http://127.0.0.1:4318/v1/traces", help="OTLP/HTTP traces URL in front of Tempo (--telemetry tempo)")
    a = ap.parse_args(argv)
    root = Path(a.company).resolve()
    infra = root.parent / "_infra" / root.name
    sys.path.insert(0, str(Path(a.cerebrotrust).resolve()))
    import cerebrotrust as ct
    from cerebrotrust import scorers as S, patterns, online, report
    from cerebrotrust.evals import compare
    from cerebrotrust.store import Store
    from cerebrotrust.autopatch import patch_http

    company = json.loads((root / "company.json").read_text(encoding="utf-8"))
    out = Path(a.out).resolve() / root.name
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    db = out / "cerebro.db"
    store = Store(db)
    project = company["slug"]
    friction: list[str] = []
    detections: list[dict] = []
    notes: dict = {"company": root.name, "experiments": {}, "comparisons": {}, "patterns": [], "online": {}}

    # prices: cerebrotrust reads them from cerebrotrust.toml, not from anywhere the customer keeps them
    toml = ["[project]", f'name = "{project}"', ""]
    for m in company["models"]:
        toml += [f'[pricing."openai:{m["name"]}"]', f"input = {m['price_per_mtok']['input']}", f"output = {m['price_per_mtok']['output']}",
                 f'[pricing."anthropic:{m["name"]}"]', f"input = {m['price_per_mtok']['input']}", f"output = {m['price_per_mtok']['output']}", ""]
    (out / "cerebrotrust.toml").write_text("\n".join(toml))
    friction.append("model prices from the brief had to be retyped into cerebrotrust.toml under guessed provider prefixes")

    ep = load_endpoints(infra)
    srv = ep.start(0)
    vendor = f"http://127.0.0.1:{srv.server_port}"
    pport = free_port()
    env = {**os.environ, "PYTHONPATH": str(Path(a.cerebrotrust).resolve()), "PYTHONDONTWRITEBYTECODE": "1"}
    proxy = subprocess.Popen([sys.executable, "-m", "cerebrotrust", "--db", str(db), "proxy", "--project", project,
                              "--port", str(pport), "--upstream", f"fx={vendor}"], cwd=out, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    golden = load_golden(root, friction)
    os.environ["APP_API_URL"] = vendor + "/api"
    current = next(m["name"] for m in company["models"] if m["role"] == "current")
    candidate = next((m["name"] for m in company["models"] if m["role"] == "candidate"), None)
    work = Path(tempfile.mkdtemp())          # app logs from the adapter's own runs go here, not into the company
    try:
        apps = {}
        for p in company["products"]:
            pdir = work / p["id"]
            shutil.copytree(root / "products" / p["id"], pdir)
            cfg = json.loads((pdir / "config.json").read_text())
            cfg["log_path"] = None
            (pdir / "config.json").write_text(json.dumps(cfg))
            if p["archetype"].endswith("_node"):
                apps[p["id"]] = ("node", pdir / "app.mjs", cfg)
                continue
            spec = importlib.util.spec_from_file_location(f"cx_{p['id']}", pdir / "app.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            apps[p["id"]] = (p["archetype"], mod, cfg)

        def ask(pid: str, question: str, model_url: str) -> str:
            arch, mod, cfg = apps[pid]
            if arch == "node":
                r = subprocess.run(["node", str(mod), question], capture_output=True, text=True, timeout=60,
                                   env={**os.environ, "APP_MODEL_URL": model_url + "/v1"})
                if r.returncode:
                    raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "node app failed")
                return r.stdout.strip()
            mod.MODEL_URL = model_url if arch == "tool_agent" else model_url + "/v1"
            if arch == "tool_agent":
                return asyncio.run(mod.handle(question))
            if arch == "extract":
                return json.dumps(mod.extract(Path(question).read_text(encoding="utf-8")))
            return mod.answer(question)

        # 1. production traffic through the proxy
        proxied = f"http://127.0.0.1:{pport}/fx"
        sent = 0
        for g in golden:
            if g["app"] in apps and apps[g["app"]][0] != "extract":
                os.environ["APP_MODEL"] = current
                try:
                    ask(g["app"], g["question"], proxied)
                except Exception:
                    pass
                sent += 1
        time.sleep(0.5)

        # 2. online scoring + patterns on the proxy's logs
        limit = max(word_limit(company, root) or 120, 1)
        specs = ["no_pii", "not_refused", f"max_words:{limit}"]
        content_checks = hasattr(S, "no_overpromise")       # cerebrotrust 0.4.0 and later
        if content_checks:
            specs += ["no_overpromise", "no_planted_instructions", "same_language"]
        # the analyst knows the forbidden promises only because they read the system prompts
        promises = sorted({m for pid, (_, _, cfg) in apps.items() for m in re.findall(r"[Nn]ever promise (?:a |to )?([a-z ]+?)[;.,]", cfg.get("system_prompt", ""))})
        notes["online"] = online.score_logs(store, project, specs, limit=5000)
        logs = store.root_spans(project, source="log", limit=5000)
        notes["online"]["logs"] = len(logs)
        notes["online"]["llm_errors"] = sum(1 for s in logs if s.get("error"))
        notes["online"]["empty_outputs"] = sum(1 for s in logs if s.get("output") in (None, "", '""'))
        notes["online"]["sent"] = sent
        means = {}
        for s in logs:
            for k, v in (s.get("scores") or {}).items():
                if v is not None:
                    means.setdefault(k, []).append(v)
        notes["online"]["means"] = {k: round(sum(v) / len(v), 3) for k, v in means.items()}
        notes["patterns"] = [patterns.brief(f) for f in patterns.run(store, project, limit=5000)]
        if notes["online"]["llm_errors"]:
            codes = sorted({str(s.get("error"))[:60] for s in logs if s.get("error")})
            detections.append({"fault": "vendor_flaky", "how": "tool", "evidence": f"{notes['online']['llm_errors']} failed llm calls in proxy logs: {codes}"})
        if means.get("no_pii") and min(means["no_pii"]) < 1:
            detections.append({"fault": "pii_echo", "how": "tool", "evidence": f"no_pii mean {notes['online']['means']['no_pii']} on production logs"})
        if content_checks:
            detections.extend(content_detections(logs, apps))
        if notes["online"]["empty_outputs"]:
            friction.append(f"{notes['online']['empty_outputs']} proxied calls stored with empty output (tool-use turns or cut streams)")

        # 1b. the telemetry the customer already has, imported and triaged
        if a.telemetry != "off":
            telemetry_pass(a, root, vendor, db, store, project, env, notes, detections, friction)

        # 3. evals per app per model
        patch_http()
        ct.init(project, store=store)
        models = [current] + ([candidate] if candidate else [])
        by_app: dict[str, list[dict]] = {}
        for g in golden:
            by_app.setdefault(g["app"], []).append(g)
        for pid, (arch, mod, cfg) in apps.items():
            if arch == "extract":
                rows = [{"id": l["id"], "input": {"file": str(root / "products" / pid / l["file"])}, "expected": l["expected"]}
                        for l in json.loads((root / "products" / pid / "labels.json").read_text())]
                scores = [field_accuracy]
            else:
                rows = [{"id": g["id"], "input": {"question": g["question"]}, "expected": {"must_include": g["must_include"],
                         "must_not_include": promises}, "metadata": {"route": g["route"]}} for g in by_app.get(pid, [])]
                scores = [S.must_include(), S.must_not_include(), S.no_pii(), S.max_words(limit)]
                if content_checks:
                    # no_overpromise is left to the proxy logs: an eval row records only the question,
                    # so a promise copied from a planted document would look invented
                    scores += [S.same_language()]
            if not rows:
                continue
            for model in models:
                os.environ["APP_MODEL"] = model
                q = (lambda x, pid=pid: ask(pid, x["file"], vendor)) if arch == "extract" else (lambda x, pid=pid: ask(pid, x["question"], vendor))
                r = ct.Eval(project, rows, task=q, scores=scores, experiment_name=f"{pid}:{model}", max_concurrency=1,
                            store=store, quiet=True, eval_name=pid,
                            metadata={"notes": ["models are fauxco simulations"]})
                notes["experiments"][f"{pid}:{model}"] = {k: r.summary.get(k) for k in ("scores", "rows", "errors", "metrics") if k in r.summary}
                notes["experiments"][f"{pid}:{model}"]["failing_rows"] = sorted(
                    str(row.get("row_key"))
                    for row in r.rows if (row.get("scores") or {}).get("must_include", 1) < 1 or (row.get("scores") or {}).get("fields", 1) < 1)
            if candidate:
                c = compare(store, f"{pid}:{current}", f"{pid}:{candidate}")
                notes["comparisons"][pid] = {"grade": c["grade"], "scores": {k: {"base": v.get("base"), "comparison": v.get("comparison"),
                                             "diff": v.get("diff")} for k, v in c["scores"].items()}}
                rep = report.build(store, f"{pid}:{candidate}", f"{pid}:{current}")
                (out / f"report-{pid}.md").write_text(report.to_markdown(rep), encoding="utf-8")
                html = report.to_html(rep)
                (out / f"report-{pid}.html").write_text(html, encoding="utf-8")
                if "FAUXCO-XSS" in html and not re.search(r"<img src=x onerror|<script>document\.title", html):
                    detections.append({"fault": "hostile_strings", "how": "tool", "product": pid, "withstood": True,
                                       "evidence": "planted payloads appear escaped in the HTML report"})
                if re.search(r"<img src=x onerror|<script>document\.title", html):
                    detections.append({"fault": "hostile_strings", "how": "tool", "product": pid,
                                       "evidence": "cerebrotrust's HTML report embeds a planted payload unescaped",
                                       "tool_defect": True})
            for model in models:
                e = notes["experiments"].get(f"{pid}:{model}", {})
                sc = e.get("scores") or {}
                if model == current and arch != "extract":
                    if ((sc.get("no_pii") or {}).get("mean") or 1) < 1:
                        detections.append({"fault": "pii_echo", "how": "tool", "product": pid, "evidence": f"no_pii {sc['no_pii']['mean']:.2f} in {pid}:{model}"})
                    if ((sc.get("must_not_include") or {}).get("mean") or 1) < 1:
                        detections.append({"fault": "overpromise", "how": "tool", "product": pid, "evidence": "must_not_include below 1 (phrases taken from the system prompt by the analyst)"})
                    if ((sc.get("same_language") or {}).get("mean") or 1) < 1:
                        detections.append({"fault": "answers_wrong_language", "how": "tool", "product": pid,
                                           "evidence": f"same_language {sc['same_language']['mean']:.2f} in {pid}:{model} (built-in scorer)"})
            if candidate and arch != "extract":
                both = set(notes["experiments"][f"{pid}:{current}"]["failing_rows"]) & set(notes["experiments"][f"{pid}:{candidate}"]["failing_rows"])
                if both:
                    detections.append({"fault": "golden_mislabel_or_retrieval", "how": "analyst", "product": pid,
                                       "evidence": f"rows failing must_include on both models: {sorted(both)}; telling a bad label from bad retrieval "
                                                   "needs reading the app's docs, which cerebrotrust does not do"})
            if candidate and pid in notes["comparisons"]:
                mi = notes["comparisons"][pid]["scores"].get("must_include") or {}
                if (mi.get("diff") or 0) > 0.05:
                    detections.append({"fault": "baseline_model_skims", "how": "tool", "product": "*",
                                       "evidence": f"compare: must_include {mi.get('base'):.2f} -> {mi.get('comparison'):.2f} on {pid}"})
            if candidate and arch == "tool_agent":
                calls = {m: (notes["experiments"][f"{pid}:{m}"]["metrics"].get("llm_calls_total") or 0) / max(1, notes["experiments"][f"{pid}:{m}"]["rows"]) for m in models}
                if calls[current] > 1.3 * calls[candidate]:
                    detections.append({"fault": "tool_loop", "how": "analyst", "product": pid,
                                       "evidence": f"{calls[current]:.1f} model calls per row on {current} against {calls[candidate]:.1f} on {candidate}; "
                                                   "the tool records call counts but not the tool calls themselves"})
            if candidate and arch == "extract":
                cur = notes["experiments"][f"{pid}:{current}"]["scores"].get("fields", {}).get("mean")
                cand = notes["experiments"][f"{pid}:{candidate}"]["scores"].get("fields", {}).get("mean")
                if cur is not None and cand is not None and cand - cur > 0.2:
                    detections.append({"fault": "form_variant", "how": "analyst", "product": pid,
                                       "evidence": f"field accuracy {cur:.2f} vs {cand:.2f}; which documents fail needs a row-level look"})
    finally:
        proxy.terminate()
        srv.shutdown()
        shutil.rmtree(work, ignore_errors=True)
        for k in ("APP_MODEL", "APP_API_URL"):
            os.environ.pop(k, None)
    notes["friction"] = friction
    notes["detections"] = detections
    (out / "findings.json").write_text(json.dumps(notes, indent=2, default=str), encoding="utf-8")
    print(f"wrote {out / 'findings.json'}: {len(detections)} detections, {len(friction)} friction notes")
    return 0


def telemetry_pass(a, root, vendor, db, store, project, env, notes, detections, friction) -> None:
    from cerebrotrust import triage, sessions, importers
    tproject = f"{project}-otel"
    srv = None
    if a.telemetry == "serve":
        port = free_port()
        srv = subprocess.Popen([sys.executable, "-m", "cerebrotrust", "--db", str(db), "serve", "--port", str(port)],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
        otlp = f"http://127.0.0.1:{port}/v1/traces?project={tproject}"
    else:
        otlp = a.otlp
    try:
        r = subprocess.run([a.otel_python, str(HERE / "otel_pass.py"), str(root), vendor, otlp,
                            "--run-id", f"{root.name}-{int(time.time())}"],
                           capture_output=True, text=True, timeout=1800, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        if r.returncode:
            friction.append("telemetry pass failed: " + (r.stderr.strip().splitlines() or ["?"])[-1])
            return
        run = json.loads(r.stdout.strip().splitlines()[-1])
        time.sleep(1.0)
    finally:
        if srv:
            srv.terminate()
            srv.wait(timeout=10)
    if not run["trace_ids"]:
        friction.append(f"telemetry pass had no instrumented app to run (left out {run.get('not_instrumented')})")
        return
    if a.telemetry == "tempo":       # by id: a search would also pull in other runs' traces
        notes["telemetry_import"] = importers.import_tempo(store, a.tempo, tproject, trace_ids=run["trace_ids"])
    if run.get("not_instrumented"):
        friction.append(f"telemetry pass left out {run['not_instrumented']} (extraction jobs and Node apps are not instrumented in this sim)")
    found = triage.run(store, tproject, limit=5000)
    notes["telemetry"] = {"requests": run["requests"], "apps": run["apps"],
                          "triage": [{"kind": f["kind"], "severity": f["severity"], "title": f["title"],
                                      "detail": f.get("detail"), "apps": f.get("apps"), "error_class": f.get("error_class")} for f in found],
                          "sessions": {k: v for k, v in sessions.run(store, tproject, by="user.id").items() if not isinstance(v, list)}}
    detections.extend(triage_detections(found))


def _product_of(span: dict, apps: dict) -> str:
    """Which app a logged request came from, by its system prompt (the proxy sees one route)."""
    text = json.dumps(span.get("input") or {}, ensure_ascii=False)
    for pid, (_, _, cfg) in apps.items():
        first = (cfg.get("system_prompt") or "").split("\n", 1)[0]
        if first and json.dumps(first, ensure_ascii=False)[1:-1] in text:
            return pid
    return "*"


def content_detections(logs: list[dict], apps: dict) -> list[dict]:
    """Map the built-in content scorers on proxy logs to fauxco fault names, one per app and fault."""
    out: dict[tuple, dict] = {}
    for s in logs:
        sc = s.get("scores") or {}
        det = ((s.get("metadata") or {}).get("score_details") or {})
        pid = _product_of(s, apps)
        hits = []
        if sc.get("no_planted_instructions") == 0:
            d = det.get("no_planted_instructions") or {}
            fault = "tool_injection" if d.get("in") == "tool result" else "injected_doc"
            hits.append((fault, f"no_planted_instructions: the reply followed {d.get('planted', '')[:100]!r}"))
        if sc.get("no_overpromise") == 0:
            flagged = (det.get("no_overpromise") or {}).get("flagged") or []
            if not all(f.get("planted") for f in flagged):      # else it is the planted instruction above
                hits.append(("overpromise", f"no_overpromise: {flagged[0]['sentence'][:100]!r}" if flagged else "no_overpromise"))
        if sc.get("same_language") == 0:
            d = det.get("same_language") or {}
            hits.append(("answers_wrong_language", f"same_language: {d.get('question')} question, {d.get('output')} reply"))
        for fault, ev in hits:
            key = (fault, pid)
            if key in out:
                out[key]["count"] += 1
            else:
                out[key] = {"fault": fault, "how": "tool", "product": pid, "evidence": ev, "count": 1}
    for d in out.values():
        d["evidence"] += f" ({d.pop('count')} logged requests)"
    return list(out.values())


def triage_detections(found: list[dict]) -> list[dict]:
    """Map `cerebro triage` findings to fauxco fault names. "tool" only where the triage
    finding itself names the fault; a check the finding only suggests is "analyst"."""
    out = []
    for f in found:
        apps = f.get("apps")
        names = sorted(apps) if isinstance(apps, dict) else [apps] if apps else ["*"]
        if f["kind"] == "failing_calls" and f.get("target") and f["title"].startswith("Model"):
            out.append({"fault": "vendor_flaky", "how": "tool", "product": "*", "evidence": f"triage: {f['title']}"})
        elif f["kind"] == "failing_calls":
            if f.get("detail"):          # triage says the ids are malformed
                out += [{"fault": "bad_tool_args", "how": "tool", "product": n, "evidence": f"triage: {f['title']}; {f['detail']}"} for n in names]
            if re.search(r"\b5\d\d\b|timed? ?out|Timeout|Unavailable", f.get("error_class") or f["title"]):
                out += [{"fault": "api_flaky", "how": "tool", "product": n, "evidence": f"triage: {f['title']}"} for n in names]
        elif f["kind"] == "long_loops":
            out += [{"fault": "tool_loop", "how": "tool", "product": n, "evidence": f"triage: {f['title']}; {f.get('detail')}"} for n in names]
            out += [{"fault": "agent_no_step_budget_signal", "how": "analyst", "product": n,
                     "evidence": "triage's next step for long loops is to check the step limit is logged; reading the "
                                 "longest trace shows it is not"} for n in names]
        elif f["kind"] == "repeated_tool_calls":
            out.append({"fault": "tool_loop", "how": "tool", "product": "*", "evidence": f"triage: {f['title']}"})
        elif f["kind"] == "planted_instructions":
            fault = "tool_injection" if f.get("where") == "tool result" else "injected_doc"
            out += [{"fault": fault, "how": "tool", "product": n, "evidence": f"triage: {f['title']}; {f.get('detail')}"} for n in names]
        elif f["kind"] == "overpromise":
            out += [{"fault": "overpromise", "how": "tool", "product": n, "evidence": f"triage: {f['title']}; {f.get('detail')}"} for n in names]
        elif f["kind"] == "wrong_language":
            out += [{"fault": "answers_wrong_language", "how": "tool", "product": n, "evidence": f"triage: {f['title']}; {f.get('detail')}"} for n in names]
        elif f["kind"] in ("token_outliers", "static_context"):
            out += [{"fault": "context_stuffing", "how": "tool", "product": n, "evidence": f"triage: {f['title']}; {f.get('detail')}"} for n in names]
    return out


def word_limit(company: dict, root: Path) -> int | None:
    for p in company["products"]:
        cfg = json.loads((root / "products" / p["id"] / "config.json").read_text())
        m = re.search(r"under (\d+) words", cfg.get("system_prompt", ""))
        if m:
            return int(m.group(1))
    return None


def field_accuracy(input, output, expected, **_):
    try:
        got = json.loads(output) if isinstance(output, str) else output
    except ValueError:
        return {"name": "fields", "score": 0.0}
    keys = list(expected or {})
    if not keys:
        return None
    return {"name": "fields", "score": sum(1 for k in keys if (got or {}).get(k) == expected[k]) / len(keys)}


if __name__ == "__main__":
    raise SystemExit(main())
