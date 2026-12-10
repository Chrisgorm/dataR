"""datawork: connect a dataset, answer the forks, get a report.

  datawork sources                         what it can connect to
  datawork probe SOURCE                    size, columns, Big/Small suggestion; loads nothing
  datawork init SOURCE [--yes]             guided run: asks each fork, saves workflow.yaml, runs
  datawork run workflow.yaml               replay a saved workflow (resumes Big runs)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from . import scale, spec as specmod
from .connectors import REGISTRY, Context, resolve
from .decisions import Asker, Decision
from .engine import Run, describe_tables


def _opts(pairs: list[str] | None) -> dict:
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise SystemExit(f"--option takes key=value, got {p!r}")
        k, v = p.split("=", 1)
        out[k] = yaml.safe_load(v)  # numbers, booleans, lists and {json} work
    return out


def cmd_sources(_args) -> int:
    for c in REGISTRY:
        print(f"{c.kind:12} {c.about}")
        for ex in c.examples:
            print(f"{'':12}   {ex}")
    return 0


def cmd_probe(args) -> int:
    conn = resolve(specmod.expand_env(args.source), _opts(args.option), args.type)
    work = Path(args.workdir or "datawork_runs/_probe")
    pr = conn.probe(Context(workdir=work))
    mode, why = scale.suggest(pr)
    print(f"source   {args.source}  [{pr.kind}]")
    print(f"rows     {'unknown' if pr.rows is None else f'{pr.rows:,}'}{'' if pr.rows_exact else ' (estimate)'}")
    print(f"size     {scale.human(pr.bytes)}")
    for n in pr.notes:
        print(f"note     {n}")
    for k, v in pr.choices.items():
        print(f"choose   {k}: {', '.join(map(str, v[:20]))}{' ...' if len(v) > 20 else ''}")
    print(f"suggest  {mode.upper()}: {why}")
    if pr.columns:
        print("columns")
        for name, t in pr.columns:
            print(f"  {name:32} {t}")
    if pr.preview is not None and len(pr.preview):
        print()
        print(pr.preview.head(5).to_string(max_colwidth=30))
    return 0


def cmd_init(args) -> int:
    from .wizard import guided
    base: dict = {"source": {"uri": args.source, "type": args.type, "options": _opts(args.option)}}
    if args.name:
        base["name"] = args.name
    if args.workdir:
        base["workdir"] = args.workdir
    answers = _opts(args.set)
    asker = Asker(interactive=not args.yes and sys.stdin.isatty(), answers=answers)
    if not asker.interactive and not args.yes:
        print("(no terminal: taking every suggestion; pass --yes to say so, or --set key=value to answer)")
    spec, run = guided(args.source, asker, base, args.output)
    _finish(run)
    return 0


def cmd_run(args) -> int:
    spec = specmod.load(args.workflow)
    if args.full:
        spec["scale"]["sample_rows"] = None
    overrides = []
    for k, v in _opts(args.set).items():
        cur = spec
        *path, last = k.split(".")
        for p in path:
            cur = cur.setdefault(p, {})
        overrides.append(Decision(path[0] if path else "run", k, f"Override {k} for this run", [],
                                  cur.get(last), v, "--set on the command line", "person").to_dict())
        cur[last] = v
    spec["decisions"] = list(spec.get("decisions") or []) + overrides
    run = Run(spec)
    try:
        run.run(args.start_step, args.stop_step, force=args.force)
    finally:
        _finish(run)
    return 0


def _finish(run: Run) -> None:
    rep = (run.state["steps"].get("report") or {}).get("stats") or {}
    if args_tables := describe_tables(run.con):
        print("\ntables: " + ", ".join(f"{t} ({n:,})" for t, n in args_tables if not t.startswith("_")))
    if rep.get("index"):
        print(f"open: {rep['index']}")
    run.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="datawork", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sources", help="list the source types").set_defaults(fn=cmd_sources)

    p = sub.add_parser("probe", help="inspect a source without loading it")
    p.add_argument("source")
    p.add_argument("--type", default="auto")
    p.add_argument("--option", "-O", action="append", help="connector option key=value (repeatable)")
    p.add_argument("--workdir")
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("init", help="guided run that saves a workflow")
    p.add_argument("source")
    p.add_argument("--type", default="auto")
    p.add_argument("--option", "-O", action="append", help="connector option key=value (repeatable)")
    p.add_argument("--name")
    p.add_argument("--workdir")
    p.add_argument("--output", "-o", help="where to save workflow.yaml (default: <workdir>/workflow.yaml)")
    p.add_argument("--yes", "-y", action="store_true", help="take every suggestion without asking")
    p.add_argument("--set", action="append", help="answer a fork up front: key=value, e.g. mode=big")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("run", help="run a saved workflow")
    p.add_argument("workflow")
    p.add_argument("--start-step", choices=specmod.STEPS)
    p.add_argument("--stop-step", choices=specmod.STEPS)
    p.add_argument("--force", action="store_true", help="redo finished steps (Big)")
    p.add_argument("--full", action="store_true", help="drop the smoke-run row cap")
    p.add_argument("--set", action="append", help="override a setting: dotted.key=value")
    p.set_defaults(fn=cmd_run)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
