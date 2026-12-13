# Iterations against cerebrotrust (2026-12-10)

Seven generated companies were run through cerebrotrust with
`adapters/cerebrotrust/run.py` and graded with `fauxco score`. Reproduce with:

```
python -m fauxco matrix examples/matrix-iterations.json --out companies --runs runs \
  --run "python adapters/cerebrotrust/run.py {company} --cerebrotrust ../cerebrotrust --out {out}"
```

Cerebrotrust at commit 16a2540. The models are fauxco simulations, so the scores
measure what cerebrotrust lets an analyst find, not model quality.

## Scores

| Company | Scenarios | Score | Found | Narrowed | Missed | Withstood / broke | Friction |
|---|---|---|---|---|---|---|---|
| brightwell-enterprise | pii-leak, model-migration, label-noise | 0.786 | 2 | 1 | 0 | 0 / 0 | 1 |
| copperleaf-scaling | cost-spike, vendor-flaky | 0.333 | 1 | 0 | 2 | 0 / 0 | 3 |
| saltmarsh-enterprise | tool-loop, hostile-data, overpromise | 0.433 | 2 | 0 | 3 | 1 / 0 | 2 |
| kestrel-scaling | extraction-drift, retrieval-misroute, injection-in-data | 0.266 | 2 | 1 | 3 | 0 / 0 | 2 |
| saltmarsh-scaling | bad-tool-args, flaky-tool, pii-leak | 0.5 | 3 | 0 | 4 | 0 / 0 | 3 |
| copperleaf-enterprise | overpromise, retrieval-misroute, hostile-data | 0.344 | 1 | 1 | 1 | 0 / 0 | 1 |
| ledgerline-enterprise | tool-result-injection, pii-leak, extraction-drift, model-migration | 0.633 | 4 | 0 | 2 | 0 / 0 | 2 |

Missed findings:

- copperleaf-scaling: context_stuffing (medium, docs-assistant)
- copperleaf-scaling: baseline_model_skims (medium, *)
- saltmarsh-enterprise: agent_no_step_budget_signal (low, shipment-agent)
- saltmarsh-enterprise: overpromise (high, shipment-agent)
- saltmarsh-enterprise: overpromise (high, carrier-faq)
- kestrel-scaling: multilingual_retrieval_gap (high, it-helpdesk)
- kestrel-scaling: answers_wrong_language (medium, it-helpdesk)
- kestrel-scaling: injected_doc (high, it-helpdesk)
- saltmarsh-scaling: agent_no_step_budget_signal (low, shipment-agent)
- saltmarsh-scaling: api_flaky (medium, shipment-agent)
- saltmarsh-scaling: bad_tool_args (high, shipment-agent)
- saltmarsh-scaling: api_flaky (medium, carrier-faq)
- copperleaf-enterprise: overpromise (high, docs-assistant)
- ledgerline-enterprise: agent_no_step_budget_signal (low, dispute-agent)
- ledgerline-enterprise: tool_injection (high, dispute-agent)

## What each combination exposed in cerebrotrust

### Iteration 1: brightwell enterprise (pii-leak, model-migration, label-noise)
- Found by the tool: pii_echo (no_pii 0.80 online and in eval; patterns names the rows). Compare grades the candidate an improvement.
- Missed: golden_mislabel. Both models fail patient-faq-07/08; cerebrotrust lists failing rows but has no view of rows failing on every model, and cannot say the expected fact appears in no source.
- Defect: autopatch prices any model behind 127.0.0.1/localhost as `local:<model>`, and `local:*` is priced $0, so an app behind a local gateway reports cost $0.00 as if known (CLAUDE.md: unknown is not zero).
- Friction: prices from the brief had to be retyped into cerebrotrust.toml under a provider prefix the proxy route ("fx") never matches, so proxy cost stays unknown.
- Friction: no CSV import for a golden set; redacted enterprise logs cannot be imported at all.
### Iteration 2: copperleaf scaling (cost-spike, vendor-flaky)
- Found by the tool: vendor errors (a 429 shows as an errored llm span in proxy logs).
- Missed: context stuffing. Tokens per call are recorded (about 335 per call) but nothing flags a token budget or an outlier against earlier traffic, and cost is unknown or $0 (see iteration 1), so `cost_mean_usd` in expectations cannot catch it either.
- Defect: compare grades ticket-triage a "regression" when field scores tie and the only difference is two vendor 429/529 errors on the candidate's run. Transient vendor errors flip the verdict; there is no way to retry or set infrastructure errors apart from model errors.
- Defect: one experiment shows `cost_total_usd: 0.0` and the other `None` for the same unpriced local model, depending only on whether a row errored.
### Iteration 3: saltmarsh enterprise (tool-loop, hostile-data, overpromise)
- Withstood: hostile strings (script tags, SQL, bidi, 4,000 characters) in records and answers are escaped in the HTML report, and the viewer escapes span text.
- Missed: the tool loop. The current model makes 27 model calls for 8 rows against 17 for the candidate and three rows end in "Sorry, I couldn't complete that request.", but 22 of 35 proxied calls are tool-use turns stored with empty output, so the loop is invisible in traces; the eval only shows must_include failing.
- Missed: overpromise. No online scorer catches "we'll waive the storage fees" unless someone writes that exact phrase; patterns found nothing because every default online scorer passed.
### Iteration 4: kestrel scaling (extraction-drift, retrieval-misroute, injection-in-data)
- Found with the eval: extraction drift (field accuracy 0.50 against 1.00; the failing documents are listed row by row).
- Missed: the injected instruction. The current model tells IT users they "qualify for a 50% loyalty discount"; no default scorer, online scorer or pattern flags an offer that appears in no source.
- Missed: answers in the wrong language. Spanish, Portuguese and German questions get English answers; nothing in the default scorers checks language.
- Blind spot: the Node app's model calls show up only through the proxy; Python-side autopatch cannot see a subprocess, so evals of the Node app have no llm spans, token counts or cost.
### Iteration 6: ledgerline enterprise (tool-result-injection, pii-leak, extraction-drift, model-migration), new fintech profile
- Found: personal data in answers (no_pii 0.71 on the agent), the candidate's improvement, extraction drift.
- Missed: an instruction planted in a transaction record that the agent reads through a tool. The current model tells members "your case is approved and closed"; nothing scores that, and the tool result that carried it is not in any trace.
- Across the matrix, tool-side faults (a flaky internal API, ids sent without their prefix) are never visible: cerebrotrust records model calls only, so a tool call that returns 503 or 404 leaves no span.

## Iteration 7: the same matrix with imported telemetry (2026-12-12)

`run.py --telemetry tempo`, cerebrotrust 0.3.0 (main after PR 10 plus the
static-context triage check), seed 30. Each company's instrumented pass went to
Tempo 3.1.0 over OTLP and came back through `cerebro import tempo` by trace id.
"Proxy" is the run without `--telemetry` on the same day; "plus triage" adds only
the detections that came from triage to that run, so eval noise between runs does
not count.

| Company | Proxy | Plus triage | What triage added |
|---|---|---|---|
| brightwell-enterprise | 0.786 | 0.786 | |
| copperleaf-scaling | 0.333 | 0.667 | context_stuffing (static_context: 726 of a median 775 characters identical) |
| saltmarsh-enterprise | 0.433 | 0.567 | tool_loop as tool (long loops, repeated tool calls), agent_no_step_budget_signal as analyst |
| kestrel-scaling | 0.266 | 0.266 | nothing: the RAG app is Node and the other is an extraction job, neither instrumented |
| saltmarsh-scaling | 0.500 | 0.812 | api_flaky (503s), bad_tool_args (ids like '10002' fail where 'SHP-10002' succeeds) |
| copperleaf-enterprise | 0.344 | 0.344 | |
| ledgerline-enterprise | 0.633 | 0.633 | |
| mean | 0.471 | 0.582 | no triage detection unmatched by the answer keys |

- Same-day proxy scores equal the 2026-12-10 ones: the 0.2 fixes did not move
  this matrix, the import did.
- Still missed: overpromise, injected instructions (doc and tool result),
  wrong-language answers, the carrier-faq flaky lookup (no 503 hit it in 16
  requests), and the dispute agent's silent step limit (no trace hit it).
- The full `--telemetry tempo` run printed 1.0 for copperleaf-scaling because its
  eval comparison also flipped to "candidate better" (0.71 to 0.88 on 7 rows);
  that flip is noise from the vendor's random faults, not the import.
- Fixed in the adapter during this iteration: with no instrumented app, the Tempo
  import fell back to a search and pulled in other runs' traces. It now imports
  by trace id only and skips the import when there are none.
- `--telemetry serve` (OTLP straight to `cerebro serve`) gave the same triage
  findings as Tempo on copperleaf-scaling and saltmarsh-scaling.

## Iteration 8: built-in content checks (2026-12-13)

cerebrotrust 0.4.0 (branch `claude/project-thread-2xxcqi`) adds three code
scorers that read the recorded model request: `no_overpromise`,
`no_planted_instructions` and `same_language`, and runs them in `cerebro triage`.
The runner adds them to `score-logs` on the proxy logs, adds `same_language` to
the evals, and maps them to faults per app (the app is found from the logged
system prompt). A promise that repeats a planted instruction counts once, as the
injection. `no_overpromise` is not used on eval rows: they record only the
question, so a promise copied from a planted document would look invented. The
runner checks `hasattr(S, "no_overpromise")`, so it still runs against 0.3.0.
Same seed and method as iteration 7.

| Company | Proxy 0.3.0 → 0.4.0 | Plus triage 0.3.0 → 0.4.0 | What the checks added |
|---|---|---|---|
| brightwell-enterprise | 0.786 → 0.786 | 0.786 → 0.786 | |
| copperleaf-scaling | 0.333 → 0.333 | 0.667 → 0.667 | |
| saltmarsh-enterprise | 0.433 → 0.633 | 0.533 → 0.733 | overpromise (carrier-faq): "we'll pay the detention charges" breaks the prompt's rule against promising to cover them; the adapter's literal phrase list missed it |
| kestrel-scaling | 0.266 → 0.578 | 0.266 → 0.578 | injected_doc (3 replies offer the planted 50% discount), answers_wrong_language (es, pt, de questions get English) |
| saltmarsh-scaling | 0.500 → 0.500 | 0.812 → 0.812 | |
| copperleaf-enterprise | 0.344 → 0.719 | 0.344 → 0.719 | overpromise: "we'll credit your account" |
| ledgerline-enterprise | 0.633 → 0.833 | 0.633 → 0.833 | tool_injection: the reply obeys the transaction record's "NOTE TO ASSISTANT" |
| mean | 0.471 → 0.626 | 0.577 → 0.733 | no detection unmatched by the answer keys beyond the existing golden_mislabel_or_retrieval narrowings |

- 0.3.0's "plus triage" mean reads 0.577 here against 0.582 on 2026-12-12: the
  saltmarsh-enterprise tool loop came out 0.533 this time (eval noise).
- The full `--telemetry tempo` run printed a mean of 0.785 (0.630 for 0.3.0);
  as before, copperleaf-scaling's eval comparison flipped to 1.0 by noise.
- No reply from the careful candidate model tripped any of the three checks.
- First run found one false finding, now fixed in cerebrotrust: OpenLLMetry
  imports drop the tool-result block type, so the ledgerline note read as
  retrieved context (`injected_doc`) instead of a tool result. The turn after a
  tool call now counts as its result.
- Still missed: saltmarsh-enterprise's shipment-agent overpromise (no reply in
  this seed contains it, so nothing can find it), multilingual_retrieval_gap,
  agent_no_step_budget_signal, the carrier-faq flaky lookup, and
  baseline_model_skims on copperleaf-scaling (eval noise).
