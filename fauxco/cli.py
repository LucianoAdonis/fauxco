from __future__ import annotations

import argparse, json, os, sys
from pathlib import Path

from . import generate as g


def matrix(a) -> int:
    import shlex, subprocess
    from . import score as S
    spec = json.loads(Path(a.spec).read_text())
    out, runs, results = Path(a.out), Path(a.runs), []
    for i, c in enumerate(spec["companies"]):
        root = g.build(c["profile"], c.get("stage", "pilot"), c.get("scenarios", []), c.get("seed", spec.get("seed", 1) + i), out)
        print(f"generated {root.name}", file=sys.stderr)
        if not a.run:
            continue
        cmd = a.run.format(company=shlex.quote(str(root)), out=shlex.quote(str(runs)))
        subprocess.run(cmd, shell=True, check=False)
        f = runs / root.name / "findings.json"
        if f.exists():
            results.append(S.score(S.load(f), S.load(out / "_answer_keys" / f"{root.name}.json")))
    if results:
        md = S.to_markdown(results)
        (runs / "matrix.md").write_text(md, encoding="utf-8")
        (runs / "matrix.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(md)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="fauxco", description="Generate fictional companies to test AI tooling against.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list profiles, stages and scenarios")
    n = sub.add_parser("new", help="generate a company")
    n.add_argument("profile")
    n.add_argument("--stage", default="pilot", choices=list(g.STAGES))
    n.add_argument("--scenario", action="append", default=[])
    n.add_argument("--seed", type=int, default=1)
    n.add_argument("--out", default="companies")
    n.add_argument("--no-traffic", action="store_true", help="skip generating production logs")
    u = sub.add_parser("up", help="run a company's fake vendor and internal APIs")
    u.add_argument("company", help="path to a generated company folder")
    u.add_argument("--port", type=int)
    sc = sub.add_parser("score", help="grade a findings file against a company's answer key")
    sc.add_argument("findings")
    sc.add_argument("key")
    sc.add_argument("--json", action="store_true")
    m = sub.add_parser("matrix", help="generate a batch of companies from a spec, optionally run a tool on each and score it")
    m.add_argument("spec", help='JSON: {"seed": 1, "companies": [{"profile": "...", "stage": "...", "scenarios": [...]}]}')
    m.add_argument("--out", default="companies")
    m.add_argument("--run", help="command run per company; {company} and {out} are filled in; it must write {out}/<company>/findings.json")
    m.add_argument("--runs", default="runs")
    a = ap.parse_args(argv)
    if a.cmd == "score":
        from . import score as S
        r = S.score(S.load(a.findings), S.load(a.key))
        print(json.dumps(r, indent=2) if a.json else S.to_markdown([r]))
        return 0
    if a.cmd == "matrix":
        return matrix(a)
    if a.cmd == "list":
        for slug, p in g.profiles().items():
            print(f"profile  {slug:12} {p['name']}: " + ", ".join(f"{x['id']} ({x['archetype']}, {x['min_stage']}+)" for x in p["products"]))
        for s, v in g.STAGES.items():
            print(f"stage    {s:12} {v['summary']}")
        for s, v in g.SCENARIOS.items():
            print(f"scenario {s:20} plants {', '.join(v['faults']) or '(none)'}")
        return 0
    if a.cmd == "up":
        root = Path(a.company).resolve()
        infra = root.parent / "_infra" / root.name
        if not (infra / "endpoints.py").exists():
            print(f"no infrastructure for {root.name} at {infra}", file=sys.stderr)
            return 2
        args = [sys.executable, str(infra / "endpoints.py")] + (["--port", str(a.port)] if a.port else [])
        os.execv(sys.executable, args)
    root = g.build(a.profile, a.stage, a.scenario, a.seed, Path(a.out), run_traffic=not a.no_traffic)
    key = json.loads((root.parent / "_answer_keys" / f"{root.name}.json").read_text())
    print(f"wrote {root}  ({len(key['findings'])} planted findings in _answer_keys/; give the tool only the company folder)")
    print(f"start its endpoints with: python -m fauxco up {root}")
    return 0
