# fauxco

Generate fictional companies to test AI observability and eval tools against.
Each company comes with its own AI apps, a fake model vendor and internal API,
production logs in its own format, a golden set of uneven quality, a customer
brief, and an answer key of planted faults that is kept apart from the company
folder. The same seed always produces the same company and the same traffic.

Standard library only, Python 3.11+. Node 18+ only for the Node app.

```
python -m fauxco list
python -m fauxco new saltmarsh --stage scaling --scenario tool-loop --scenario vendor-flaky --seed 4
python -m fauxco up companies/saltmarsh-scaling-4          # fake vendor + internal API
cd companies/saltmarsh-scaling-4 && cat BRIEF.md
python products/shipment-agent/app.py "Why is SHP-10002 held at customs?"
```

A company = **profile x stage x scenarios x seed**.

## What gets written

```
companies/
  saltmarsh-scaling-4/            give the tool under test this folder only
    BRIEF.md                      what the customer tells you
    company.json                  company, teams, constraints, models and prices (no faults)
    products/<id>/                app.py or app.mjs (imports no tool), config.json, data
    logs/                         production logs in the stage's format (pilot and later)
    evals/                        golden.csv (scaling) or golden.jsonl (enterprise)
    SLA.md                        enterprise only
  _infra/saltmarsh-scaling-4/     endpoints.py + company.json with the planted faults
  _answer_keys/saltmarsh-scaling-4.json   what a good review should find
```

## Catalog

| Piece | Where | Extend by |
|---|---|---|
| Profiles | `fauxco/catalog/profiles/*.json` | dropping in a JSON file |
| Stages | `fauxco/catalog/stages.json` | editing the stage table |
| Scenarios | `fauxco/catalog/scenarios.json` | adding an entry (brief + faults) |
| App archetypes | `fauxco/templates/` | adding a template |
| Fake vendor and faults | `fauxco/templates/endpoints.py` | adding a fault branch |

**Profiles:** Ledgerline (fintech: dispute agent, card FAQ, dispute-form extractor), Brightwell Family Clinics (healthcare: patient FAQ, intake extractor),
Copperleaf Software (B2B SaaS: docs assistant, ticket triager), Saltmarsh Freight
(logistics: async tool-using shipment agent, carrier FAQ), Kestrel Fabrication
(internal IT: multilingual Node helpdesk, access-request extractor).

**Stages:** prototype, pilot, scaling, enterprise. Later stages add apps, logs
(text, then JSON, then redacted), golden sets, a candidate model and an SLA.

**Archetypes:**

| Archetype | API it speaks | Exercises |
|---|---|---|
| `support_rag` | OpenAI chat, urllib | retrieval, record lookup, base-URL proxying |
| `extract` | OpenAI chat, urllib | structured output, field-level scoring |
| `tool_agent` | Anthropic Messages, async, stdlib HTTP or the official SDK (`APP_CLIENT=sdk`) | tool loops, streaming, retries, prompt caching usage |
| `support_rag_node` | OpenAI chat, streamed, Node `fetch` | non-Python apps, SSE |

**Scenarios:** model-migration, pii-leak, overpromise, retrieval-misroute,
flaky-tool, cost-spike, injection-in-data, label-noise, extraction-drift,
tool-loop, bad-tool-args, tool-result-injection, vendor-flaky (429, 529/503, 500, cut streams),
hostile-data (script, SQL, bidi and 4,000-character strings in records).

## The fake vendor

`endpoints.py` serves `/v1/chat/completions` (tools, streaming, `stream_options.include_usage`),
`/v1/messages` (tools, streaming events, cache creation and read usage), `/v1/models`
and `/api/<collection>/<id>`. Two simulated models: `<slug>-swift` (current: cheap,
skims, carries the planted faults) and `<slug>-sage` (candidate: careful, 12x the
price, slower). They are rule-based, not language models, so every run is identical.

## Tests

```
python -m unittest discover -s tests
```

## Scoring a tool

A tool run produces `findings.json` (format in `fauxco/score.py`); `fauxco score`
grades it against the answer key, and `fauxco matrix` generates a batch of
companies, runs a tool on each and writes `matrix.md`:

```
python -m fauxco matrix examples/matrix-iterations.json --out companies --runs runs \
  --run "python adapters/cerebrotrust/run.py {company} --cerebrotrust ../cerebrotrust --out {out}"
```

`adapters/cerebrotrust/run.py` is the first adapter: it drives a company through
cerebrotrust's proxy, online scoring, patterns, evals, compare and reports, and
records each manual step it needed as friction. Detections say whether the tool
showed the problem itself (`tool`) or an analyst had to infer it (`analyst`).

With `--telemetry tempo` (or `serve`) it also runs `adapters/cerebrotrust/otel_pass.py`:
the same questions with the apps instrumented as customers usually have them
(OpenLLMetry for the Anthropic and OpenAI SDKs, urllib HTTP spans) and exported
over OTLP, into Tempo (`--tempo`, `--otlp`) or straight to `cerebro serve`. The
runner imports those traces by id and maps `cerebro triage` findings to faults.
The pass needs the OpenTelemetry packages listed in `otel_pass.py`; point
`--otel-python` at an interpreter that has them. Templated RAG apps and agents
take `APP_CLIENT=sdk` to call the model through the official SDK.

Every answer key carries a calibration block: the candidate model is run on every
golden row with vendor faults off. Rows it fails that no planted finding explains,
and planted rows it still passes, are listed; the tests require both lists empty.
