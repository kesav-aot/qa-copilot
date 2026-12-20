"""The mutation gate: a module may never catch fewer deliberate bugs than before."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mutation_gate", ROOT / "scripts" / "mutation_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def results(tmp_path, codes: dict[str, int]) -> Path:
    meta = tmp_path / "mutants" / "qa_copilot" / "sanitize" / "sanitizer.py.meta"
    meta.parent.mkdir(parents=True)
    meta.write_text(json.dumps({"exit_code_by_key": codes}))
    return tmp_path / "mutants"


def test_scores_count_killed_survived_and_untested(tmp_path):
    mutants = results(tmp_path, {"a": 1, "b": 1, "c": 36, "d": 0, "e": 33, "f": 34})
    score = gate.scores(mutants)["qa_copilot/sanitize/sanitizer.py"]
    # a, b killed; c timed out (noticed); d survived; e untested; f skipped (ignored)
    assert (score["killed"], score["survived"], score["no_tests"]) == (3, 1, 1)
    assert score["score"] == 0.6
    assert score["survivors"] == ["d", "e"]


def test_a_drop_below_the_baseline_fails(tmp_path):
    mutants = results(tmp_path, {"a": 1, "b": 0})
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"qa_copilot/sanitize/sanitizer.py": 0.9}))
    assert gate.main(["--mutants", str(mutants), "--baseline", str(baseline)]) == 1


def test_at_or_above_the_baseline_passes(tmp_path):
    mutants = results(tmp_path, {"a": 1, "b": 0})
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"qa_copilot/sanitize/sanitizer.py": 0.5}))
    assert gate.main(["--mutants", str(mutants), "--baseline", str(baseline)]) == 0


def test_the_baseline_only_ever_moves_up(tmp_path):
    mutants = results(tmp_path, {"a": 1, "b": 0})  # 50%
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({"qa_copilot/sanitize/sanitizer.py": 0.8}))
    gate.main(["--mutants", str(mutants), "--baseline", str(baseline), "--update"])
    assert json.loads(baseline.read_text(encoding="utf-8"))["qa_copilot/sanitize/sanitizer.py"] == 0.8


def test_no_results_is_not_a_pass(tmp_path):
    assert gate.main(["--mutants", str(tmp_path / "none")]) == 2
