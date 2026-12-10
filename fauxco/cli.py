from __future__ import annotations

import argparse, json, os, sys
from pathlib import Path

from . import generate as g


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
    a = ap.parse_args(argv)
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
