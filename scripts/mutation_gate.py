"""Hold the mutation score of the security modules at or above a baseline.

Run after `mutmut run`:

    python scripts/mutation_gate.py            # exit 1 if any module dropped
    python scripts/mutation_gate.py --update   # record today's scores as the baseline

A module's score is the share of its mutants that some test killed. A
surviving mutant in sanitize/ or policy/ is a change - a flipped comparison, a
deleted check - that would let a secret out or skip an approval with every
test still green. The baseline only ever moves up: write the test that kills
a survivor, then run with --update.

Standard library only. Reads mutmut 3's result files under mutants/.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "mutation-baseline.json"

# mutmut 3's exit codes. A timeout or a crash means the tests noticed.
KILLED = {1, 3, -24, 24, 36, 152, 255, -11, -9}
SURVIVED = {0}
NO_TESTS = {5, 33}


def scores(mutants: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for meta in sorted(mutants.rglob("*.py.meta")):
        module = meta.relative_to(mutants).as_posix().removesuffix(".meta")
        codes = json.loads(meta.read_text(encoding="utf-8")).get("exit_code_by_key", {})
        killed = sum(c in KILLED for c in codes.values())
        survived = [k for k, c in codes.items() if c in SURVIVED]
        untested = [k for k, c in codes.items() if c in NO_TESTS]
        total = killed + len(survived) + len(untested)
        if not total:
            continue
        out[module] = {
            "score": round(killed / total, 4),
            "killed": killed,
            "survived": len(survived),
            "no_tests": len(untested),
            "survivors": sorted(survived + untested),
        }
    return out


def compare(current: dict[str, dict], baseline: dict[str, float]) -> list[str]:
    drops = []
    for module, floor in sorted(baseline.items()):
        if module not in current:
            drops.append(f"{module}: no mutation results (was {floor:.0%})")
        elif current[module]["score"] + 1e-9 < floor:
            drops.append(
                f"{module}: {current[module]['score']:.1%}, below its baseline of {floor:.1%}"
            )
    return drops


def table(current: dict[str, dict], baseline: dict[str, float]) -> str:
    lines = [
        "| Module | Score | Baseline | Killed | Survived | No test |",
        "|---|---|---|---|---|---|",
    ]
    for module, r in sorted(current.items()):
        floor = baseline.get(module)
        lines.append(
            f"| `{module}` | {r['score']:.1%} | {'' if floor is None else f'{floor:.1%}'} "
            f"| {r['killed']} | {r['survived']} | {r['no_tests']} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mutants", default=str(ROOT / "mutants"))
    ap.add_argument("--baseline", default=str(BASELINE))
    ap.add_argument("--update", action="store_true", help="record the current scores")
    ap.add_argument("--show", type=int, default=10, help="survivors to list per module")
    args = ap.parse_args(argv)

    current = scores(Path(args.mutants))
    if not current:
        print("no mutation results found - run `mutmut run` first", file=sys.stderr)
        return 2
    baseline_path = Path(args.baseline)
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.is_file() else {}

    if args.update:
        # Only ever up: a module's floor never drops by recording a worse run.
        merged = {
            m: max(r["score"], baseline.get(m, 0.0)) for m, r in sorted(current.items())
        }
        baseline_path.write_text(json.dumps(merged, indent=2) + "\n")
        print(f"baseline written to {baseline_path}")
        return 0

    print(table(current, baseline))
    for module, r in sorted(current.items()):
        if r["survivors"] and args.show:
            print(f"\n{module}: {len(r['survivors'])} not killed, for example:")
            for name in r["survivors"][: args.show]:
                print(f"  mutmut show {name}")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("### Mutation score of the security modules\n\n" + table(current, baseline) + "\n")

    drops = compare(current, baseline)
    if drops:
        print("\nThe tests catch fewer deliberate bugs than before:", file=sys.stderr)
        for drop in drops:
            print(f"  {drop}", file=sys.stderr)
        return 1
    print("\nNo module is below its baseline.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
