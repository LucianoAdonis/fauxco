"""Grade a tool's findings file against a company's answer key.

Findings file (any tool, any adapter):
    {"detections": [{"fault": "pii_echo", "how": "tool" | "analyst", "product": "patient-faq",
                     "evidence": "...", "withstood": true, "tool_defect": true}],
     "friction": ["..."]}

Credit for a "surface" finding: 1.0 when the tool's own output showed it, 0.5 when it took an
analyst's reasoning over that output, halved again when the detection only narrows it down
(e.g. "golden_mislabel_or_retrieval"). A "withstand" finding passes when the tool held up,
fails when it broke, and is unknown when the run did not test it. Weights: high 3, medium 2, low 1.
This is a first cut; the shared rubric can replace the weights without changing the file formats.
"""
from __future__ import annotations

import json
from pathlib import Path

WEIGHT = {"high": 3, "medium": 2, "low": 1}
HOW = {"tool": 1.0, "analyst": 0.5}
PARTIAL = {"golden_mislabel_or_retrieval": {"golden_mislabel", "retrieval_misroute"}}


def score(findings: dict, key: dict) -> dict:
    dets = findings.get("detections", [])
    rows, used = [], set()
    for f in key["findings"]:
        w = WEIGHT.get(f.get("severity", "medium"), 2)
        def where_ok(d: dict) -> bool:
            return f.get("product") in (None, "*") or d.get("product") in (None, "*", f.get("product"))
        same = [i for i, d in enumerate(dets) if d["fault"] == f["fault"] and where_ok(d)]
        near = [i for i, d in enumerate(dets) if f["fault"] in PARTIAL.get(d["fault"], ()) and where_ok(d)]
        if f.get("expect") == "withstand":
            broke = any(dets[i].get("tool_defect") for i in same)
            held = any(dets[i].get("withstood") for i in same)
            credit, status = (0.0, "broke") if broke else (1.0, "withstood") if held else (None, "not tested")
        elif same:
            credit, status = max(HOW.get(dets[i].get("how"), 0.5) for i in same), "found"
        elif near:
            credit, status = 0.5 * max(HOW.get(dets[i].get("how"), 0.5) for i in near), "narrowed"
        else:
            credit, status = 0.0, "missed"
        used.update(same + near)
        rows.append({"fault": f["fault"], "product": f.get("product"), "severity": f.get("severity"), "expect": f.get("expect", "surface"),
                     "status": status, "credit": credit, "weight": w})
    graded = [r for r in rows if r["credit"] is not None]
    total = sum(r["weight"] for r in graded)
    got = sum(r["weight"] * r["credit"] for r in graded)
    extra = [d for i, d in enumerate(dets) if i not in used]
    return {"company": key.get("company"), "stage": key.get("stage"), "scenarios": key.get("scenarios"),
            "score": round(got / total, 3) if total else None, "weighted": [round(got, 2), total],
            "findings": rows, "unmatched_detections": extra, "friction": findings.get("friction", []),
            "calibration_ok": not (key.get("calibration") or {}).get("unplanted_failures") and not (key.get("calibration") or {}).get("ineffective_plants")}


def to_markdown(results: list[dict]) -> str:
    lines = ["| Company | Scenarios | Score | Found | Narrowed | Missed | Withstood / broke | Friction |", "|---|---|---|---|---|---|---|---|"]
    for r in results:
        c = lambda s: sum(1 for f in r["findings"] if f["status"] == s)
        lines.append(f"| {r['company']}-{r['stage']} | {', '.join(r['scenarios']) or '(none)'} | {r['score'] if r['score'] is not None else 'n/a'} | "
                     f"{c('found')} | {c('narrowed')} | {c('missed')} | {c('withstood')} / {c('broke')} | {len(r['friction'])} |")
    lines += ["", "Missed findings:", ""]
    for r in results:
        for f in r["findings"]:
            if f["status"] == "missed":
                lines.append(f"- {r['company']}-{r['stage']}: {f['fault']} ({f['severity']}, {f['product']})")
    return "\n".join(lines) + "\n"


def load(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))
