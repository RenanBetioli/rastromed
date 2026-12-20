"""Command line interface: python3.13 -m rastromed <command> ..."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import report, service, store, harness
from .model import MAX_SEED, TEMPLATES, Params, money, pct, require_int
from .synthetic import generate

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = os.environ.get("RASTROMED_DB") or str(ROOT / ".local" / "rastromed.sqlite3")


def _print_json(data) -> None:
    print(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False))


def _summary_line(run: dict) -> str:
    case = run["case"]
    summary = run["summary"]
    return (
        "Run #%s  scenario %s (%s, seed %s)\n"
        "Case: %s — %d qualified of %d candidates, %d NIs, expected %s\n"
        "Paths: %s traced, %d selected | NIs: %d issued, %d accepted\n"
        "Recovered: %s of %s (%s) | flagged accounts: %d\n"
        "Decisions are automatic; no human review step." % (
            run.get("id", "?"), run["scenario"]["name"], run["scenario"]["template"],
            run["scenario"]["seed"], case["decision"], case["qualified_candidates"],
            case["candidate_count"], summary["ni_count"], money(case["expected_cents"]),
            summary["paths_total"], summary["path_selected_count"], summary["ni_count"],
            summary["ni_accepted_count"], money(summary["recovered_cents"]),
            money(summary["contested_cents"]), pct(summary["recovery_fraction"]),
            summary["flagged_count"]))


def _print_paths(run: dict, limit: int = 5) -> None:
    for path in run["paths"][:limit]:
        print("  #%d [%s] %s  expected %s  score %d" % (
            path["rank"], path["decision"], " -> ".join(path["account_chain"]),
            money(path["expected_cents"]), path["score"]))


def _open_db(args):
    return store.open_database(args.db)


def _cmd_generate(args) -> int:
    scenario = generate(args.template, args.seed)
    conn = _open_db(args)
    try:
        scenario_id = store.save_scenario(conn, scenario)
    finally:
        conn.close()
    if args.json:
        _print_json({
            "scenario_id": scenario_id, "name": scenario.name,
            "template": scenario.template, "seed": scenario.seed,
            "accounts": len(scenario.accounts),
            "transactions": len(scenario.transactions),
            "root_amount_cents": scenario.truth.contested_cents,
            "sha256": scenario.sha256(),
        })
    else:
        print("Scenario %s saved as #%d: %d accounts, %d transactions, root %s" % (
            scenario.name, scenario_id, len(scenario.accounts),
            len(scenario.transactions), money(scenario.truth.contested_cents)))
    return 0


def _cmd_analyze(args) -> int:
    conn = _open_db(args)
    try:
        if args.scenario_id is not None:
            scenario = store.get_scenario(conn, args.scenario_id)
        else:
            scenario_id, scenario = service.ensure_scenario(conn, args.template, args.seed)
            del scenario_id
        run = service.run_analysis(conn, scenario, Params())
    finally:
        conn.close()
    if args.json:
        _print_json(run)
    else:
        print(_summary_line(run))
        _print_paths(run)
    return 0


def _cmd_show(args) -> int:
    conn = _open_db(args)
    try:
        run = service.get_run_full(conn, args.run)
    finally:
        conn.close()
    if args.json:
        _print_json(run)
    else:
        print(_summary_line(run))
        print("Top paths:")
        _print_paths(run)
        print("Flagged accounts: %s" % (", ".join(run["simulation"]["flagged_accounts"]) or "none"))
        print("Events: %d (chain verified: %s)" % (
            len(run["events"]), run.get("events_verified", True)))
    return 0


def _cmd_report(args) -> int:
    conn = _open_db(args)
    try:
        run = service.get_run_full(conn, args.run)
    finally:
        conn.close()
    content = report.to_json(run) if args.format == "json" else report.to_markdown(run)
    if args.out == "-":
        print(content)
    else:
        Path(args.out).write_text(content + "\n", encoding="utf-8")
        print("wrote %s" % args.out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3.13 -m rastromed",
        description="RastroMED: automatic Pix MED 2.0-style recovery tracing on synthetic data.")
    parser.add_argument("--db", default=DEFAULT_DB, help="SQLite database path")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("generate", help="generate and store a synthetic scenario")
    p.add_argument("--template", choices=TEMPLATES, default="mixed")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_generate)

    p = sub.add_parser("analyze", help="run the automatic recovery analysis")
    p.add_argument("--scenario-id", type=int)
    p.add_argument("--template", choices=TEMPLATES, default="mixed")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_analyze)

    p = sub.add_parser("show", help="show a stored run")
    p.add_argument("--run", type=int, required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_show)

    p = sub.add_parser("report", help="export a stored run as Markdown or JSON")
    p.add_argument("--run", type=int, required=True)
    p.add_argument("--format", choices=("md", "json"), default="md")
    p.add_argument("--out", default="-", help="output path, or '-' for stdout")
    p.set_defaults(func=_cmd_report)

    p = sub.add_parser("benchmark", help="run the synthetic benchmark")
    p.add_argument("--cases", default=str(ROOT / "evaluation" / "cases.json"))
    p.add_argument("--output", default=str(ROOT / "evaluation" / "results.json"))
    p.set_defaults(func=_cmd_benchmark)

    p = sub.add_parser("serve", help="start the local web UI on 127.0.0.1:8767")
    p.set_defaults(func=_cmd_serve)

    p = sub.add_parser("harness", help="compare recovery policies on the synthetic suite")
    hsub = p.add_subparsers(dest="harness_action", required=True)
    hp = hsub.add_parser("list", help="list built-in policies")
    hp.set_defaults(func=_cmd_harness)
    hp = hsub.add_parser("run", help="run policies and write a JSON report")
    hp.add_argument("--policies", default=",".join(harness.DEFAULT_POLICIES),
                    help="comma list: " + ", ".join(harness.POLICY_ORDER))
    hp.add_argument("--cases", default=None, help="cases JSON (default: bench-v1)")
    hp.add_argument("--suite", default=None, help="label for the suite in the report")
    hp.add_argument("--output", default=str(ROOT / "evaluation" / "harness.json"))
    for param in harness.EDITABLE_PARAMS:
        hp.add_argument("--" + param.replace("_", "-"), dest=param, type=int, default=None)
    hp.add_argument("--json", action="store_true", help="print the full report JSON")
    hp.set_defaults(func=_cmd_harness)
    return parser


def _cmd_benchmark(args) -> int:
    from .benchmark import main as benchmark_main

    return benchmark_main(["--cases", args.cases, "--output", args.output])


def _cmd_serve(args) -> int:
    del args
    from . import server

    server.main()
    return 0


def _cmd_harness(args) -> int:
    if args.harness_action == "list":
        _print_json(harness.list_policies())
        return 0
    policies = [item.strip() for item in args.policies.split(",") if item.strip()]
    overrides = {key: getattr(args, key) for key in harness.EDITABLE_PARAMS
                 if getattr(args, key, None) is not None}
    params = harness.params_from_overrides(overrides)
    cases = None
    if args.cases:
        from .benchmark import load_cases

        cases = load_cases(args.cases)
    report_data = harness.run_harness(policies, cases, params, args.suite)
    if args.json:
        print(json.dumps(report_data, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        harness.write_report(report_data, args.output)
        print(harness.format_summary(report_data))
        print("wrote %s" % args.output)
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if hasattr(args, "seed"):
            require_int(args.seed, "seed", 0, MAX_SEED)
        return args.func(args)
    except (ValueError, KeyError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
