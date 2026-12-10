from __future__ import annotations

import argparse, json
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
    a = ap.parse_args(argv)
    if a.cmd == "list":
        for slug, p in g.profiles().items():
            print(f"profile  {slug:12} {p['name']}: {', '.join(x['id'] for x in p['products'])}")
        for s, v in g.STAGES.items():
            print(f"stage    {s:12} {v['summary']}")
        for s, v in g.SCENARIOS.items():
            print(f"scenario {s:20} plants {', '.join(v['faults']) or '(none)'}")
        return 0
    root = g.build(a.profile, a.stage, a.scenario, a.seed, Path(a.out), run_traffic=not a.no_traffic)
    key = json.loads((root.parent / "_answer_keys" / f"{root.name}.json").read_text())
    print(f"wrote {root}  ({len(key['findings'])} planted findings in {root.parent.name}/_answer_keys/; give the tool only the company folder)")
    return 0
