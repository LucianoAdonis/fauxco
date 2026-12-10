# fauxco (sketch)

Generate fictional companies, each with its own AI apps, fake model and
internal APIs, production-like logs and a hidden answer key of planted faults,
so any observability or eval tool (cerebrotrust first) can be tested against
the same, reproducible ground truth.

Standard library only, Python 3.11+.

```
python -m fauxco list
python -m fauxco new brightwell --stage scaling --scenario pii-leak --scenario retrieval-misroute --seed 7
cd companies/brightwell-scaling-7
cat BRIEF.md                               # what the "customer" tells you
python endpoints/endpoints.py              # fake model API (/v1/chat/completions) + internal API (/api/records/<id>)
python products/patient-faq/app.py "When will my lab results be ready?"
```

A company = **profile x stage x scenarios x seed**, all deterministic.

| Piece | Where | Extend by |
|---|---|---|
| Profiles (company, teams, constraints, products, data) | `fauxco/catalog/profiles/*.json` | dropping in a JSON file |
| Stages (prototype, pilot, scaling, enterprise) | `fauxco/catalog/stages.json` | editing the stage table |
| Scenarios (the customer's complaint + faults it plants) | `fauxco/catalog/scenarios.json` | adding an entry |
| App archetypes (`support_rag`, `extract`) | `fauxco/templates/<archetype>.py` | adding a template |
| Fake endpoints and simulated models | `fauxco/templates/endpoints.py` | adding a fault branch |

Generated folder:

```
BRIEF.md            the engagement brief (no spoilers)
company.json        the resolved company
products/<id>/      app.py (imports no tool), config.json, knowledge.json or documents/ + labels.json
endpoints/          endpoints.py + company.json, self-contained
logs/               production logs in the stage's in-house format (pilot+)
evals/              golden.csv (scaling) or golden.jsonl (enterprise)
SLA.md              enterprise only
```

The answer key (planted faults with where, evidence and signal) is written to
`<out>/_answer_keys/<company>.json`, outside the company folder, so an agent
under test cannot read it.

Tested against cerebrotrust's recording proxy:
`cerebro proxy --upstream fx=http://127.0.0.1:<port>` then
`APP_MODEL_URL=http://127.0.0.1:8788/fx/v1 python products/<id>/app.py "..."`.
