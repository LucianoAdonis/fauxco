"""Production traffic for one fauxco company, instrumented the way a customer's apps
already are: OpenTelemetry with OpenLLMetry (Anthropic and OpenAI SDKs) and generic
urllib HTTP spans, exported over OTLP/HTTP. No cerebrotrust import here: the point is
that the telemetry exists before cerebrotrust shows up.

    python otel_pass.py COMPANY_DIR VENDOR_URL OTLP_TRACES_URL [--passes 2] [--run-id ID]

Needs opentelemetry-sdk, opentelemetry-exporter-otlp-proto-http,
opentelemetry-instrumentation-{anthropic,openai,urllib}, anthropic and openai, so run it
with an interpreter that has them (run.py --otel-python). Prints one JSON line with
the trace ids it produced.
"""
from __future__ import annotations

import argparse, asyncio, csv, importlib.util, json, os, shutil, sys, tempfile
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("company")
    ap.add_argument("vendor")
    ap.add_argument("otlp")
    ap.add_argument("--passes", type=int, default=2)
    ap.add_argument("--run-id", default="0")
    a = ap.parse_args()
    root = Path(a.company).resolve()
    company = json.loads((root / "company.json").read_text(encoding="utf-8"))

    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    os.environ.setdefault("TRACELOOP_TRACE_CONTENT", "true")
    tp = TracerProvider(resource=Resource.create({"service.name": company["slug"], "fauxco.run": a.run_id}))
    tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=a.otlp)))
    trace.set_tracer_provider(tp)
    from opentelemetry.instrumentation.anthropic import AnthropicInstrumentor
    from opentelemetry.instrumentation.openai import OpenAIInstrumentor
    from opentelemetry.instrumentation.urllib import URLLibInstrumentor
    AnthropicInstrumentor().instrument()
    OpenAIInstrumentor().instrument()
    URLLibInstrumentor().instrument()
    tracer = trace.get_tracer("fauxco.web")

    os.environ["APP_API_URL"] = a.vendor + "/api"
    os.environ["APP_CLIENT"] = "sdk"
    os.environ["APP_MODEL"] = next(m["name"] for m in company["models"] if m["role"] == "current")
    work = Path(tempfile.mkdtemp())
    apps, skipped = {}, []
    try:
        for p in company["products"]:
            if p["archetype"] == "extract" or p["archetype"].endswith("_node"):
                skipped.append(p["id"])
                continue
            pdir = work / p["id"]
            shutil.copytree(root / "products" / p["id"], pdir)
            cfg = json.loads((pdir / "config.json").read_text())
            cfg["log_path"] = None
            (pdir / "config.json").write_text(json.dumps(cfg))
            spec = importlib.util.spec_from_file_location(f"cx_{p['id']}", pdir / "app.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            apps[p["id"]] = (p["archetype"], mod)
        questions = golden(root)
        tids, sent = [], 0
        for _ in range(a.passes):
            for i, (app, q) in enumerate(questions):
                if app not in apps:
                    continue
                arch, mod = apps[app]
                with tracer.start_as_current_span("POST /ask", kind=trace.SpanKind.SERVER) as sp:
                    sp.set_attribute("app", app)
                    sp.set_attribute("user.id", f"u{i % 7}")
                    tids.append(format(sp.get_span_context().trace_id, "032x"))
                    try:
                        if arch == "tool_agent":
                            mod.MODEL_URL = a.vendor
                            asyncio.run(mod.handle(q))
                        else:
                            mod.MODEL_URL = a.vendor + "/v1"
                            mod.answer(q)
                    except Exception as e:      # the web layer turns it into a 500
                        sp.record_exception(e)
                        sp.set_status(trace.Status(trace.StatusCode.ERROR, str(e)[:200]))
                sent += 1
        tp.force_flush()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(json.dumps({"requests": sent, "apps": sorted(apps), "not_instrumented": skipped, "trace_ids": tids}))
    return 0


def golden(root: Path) -> list[tuple[str, str]]:
    if (root / "evals" / "golden.jsonl").exists():
        rows = [json.loads(l) for l in (root / "evals" / "golden.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        return [(r["metadata"]["app"], r["input"]["question"]) for r in rows]
    if (root / "evals" / "golden.csv").exists():
        with (root / "evals" / "golden.csv").open(encoding="utf-8") as f:
            return [(r["App"], r["Question"]) for r in csv.DictReader(f)]
    return []


if __name__ == "__main__":
    sys.exit(main())
