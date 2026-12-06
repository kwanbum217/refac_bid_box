from __future__ import annotations

import contextlib
import gzip
import json
from pathlib import Path


def _write_text(cache: Path, key: str) -> None:
    bid_no, order = key.split(":")
    cache.mkdir(parents=True, exist_ok=True)
    with gzip.open(cache / f"{bid_no}_{order}.json.gz", "wt", encoding="utf-8") as handle:
        json.dump({"units": [["공고.hwp#문단 0", "본문"]]}, handle)


def _setup(tmp_path: Path):
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    autopilot.config["domain"] = "method_reclass"
    autopilot.config["text_cache"] = "cache/texts"
    cache = autopilot.repo_root / "cache" / "texts"
    cases = [
        {"key": "A1:000", "expected": "qualification", "actual": "undetermined"},
        {"key": "B2:001", "expected": "not_qualification", "actual": "undetermined"},
        {"key": "C3:000", "expected": "qualification", "actual": "qualification"},
        {"key": "D4:000", "expected": "qualification", "actual": "undetermined"},
    ]
    for case in cases:
        _write_text(cache, case["key"])
    gold_results = autopilot.paths["gold_results"]
    gold_results.parent.mkdir(parents=True, exist_ok=True)
    gold_results.write_text(json.dumps({"cases": cases}), encoding="utf-8")
    autopilot.context["selected_candidates"] = [
        {"notice_keys": ["A1:000"], "conclusion": "qualification"},
        {"notice_keys": ["B2:001"], "conclusion": "not_qualification"},
    ]
    return autopilot


def test_gate_gold_is_eval_format_with_sibling_texts(tmp_path: Path) -> None:
    autopilot = _setup(tmp_path)

    gold = autopilot._prepare_gate_gold()

    records = json.loads(gold.read_text(encoding="utf-8"))
    assert isinstance(records, list)
    by_key = {(item["bid_no"], item["ord"]): item for item in records}
    # 후보가 겨냥한 공고와 기준이 이미 맞힌 공고만 넣고, 둘 다 아닌 D4 는 뺀다.
    assert set(by_key) == {("A1", "000"), ("B2", "001"), ("C3", "000")}
    assert by_key[("A1", "000")]["verdict"] == "positive"
    assert by_key[("B2", "001")]["verdict"] == "negative"
    assert all(item["code"] for item in records)
    texts = gold.parent / "texts"
    assert sorted(path.name for path in texts.iterdir()) == [
        "A1_000.json.gz",
        "B2_001.json.gz",
        "C3_000.json.gz",
    ]
    assert not gold.resolve().is_relative_to((autopilot.paths["work_dir"] / "worktrees").resolve())


def test_gate_gold_is_loadable_by_method_eval(tmp_path: Path) -> None:
    from scripts.eval_method_reclass_rules import load_gold, load_segments

    autopilot = _setup(tmp_path)
    gold = autopilot._prepare_gate_gold()

    records = load_gold(gold)
    assert len(records) == 3
    assert all(load_segments(gold.parent / "texts", record) for record in records)


def test_gate_gold_fails_closed_without_text_cache(tmp_path: Path) -> None:
    import pytest

    from scripts.judge_autopilot import AutopilotError

    autopilot = _setup(tmp_path)
    (autopilot.repo_root / "cache" / "texts" / "A1_000.json.gz").unlink()

    with pytest.raises(AutopilotError, match="텍스트 캐시"):
        autopilot._prepare_gate_gold()


def test_eval_error_count_includes_engine_hold(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, _eval_report
    from tests.test_judge_evaluate_20261205 import (
        _eval_report_payload,
        _write_json,
    )

    table = {
        "positive": {"positive": 0, "negative": 0, "hold": 1},
        "negative": {"positive": 0, "negative": 0, "hold": 1},
        "hold": {"positive": 0, "negative": 0, "hold": 0},
    }
    gold = _write_json(
        tmp_path / "gold.json",
        [
            {"code": "R", "bid_no": "A1", "ord": "000", "verdict": "positive"},
            {"code": "R", "bid_no": "B2", "ord": "000", "verdict": "negative"},
        ],
    )
    report = _write_json(
        tmp_path / "eval.json",
        _eval_report_payload(
            table,
            [
                {
                    "code": "R",
                    "bid_no": "A1",
                    "ord": "000",
                    "gold_label": "positive",
                    "engine_label": "hold",
                },
                {
                    "code": "R",
                    "bid_no": "B2",
                    "ord": "000",
                    "gold_label": "negative",
                    "engine_label": "hold",
                },
            ],
        ),
    )

    confusion, errors, records = _eval_report(report, gold)

    # 평가 스크립트는 엔진 보류도 오답 목록에 적는다. 확정 오답만 세면 기준 규칙이
    # 보류로 둔 합의 골드 공고 때문에 error_count_mismatch 로 거부된다.
    assert records == 2
    assert len(errors) == 2
    assert confusion.confirmed_errors() == 0
    assert ConfusionMatrix(table).listed_errors() == 2


def test_gate_writes_empty_expect_for_method_reclass(tmp_path: Path) -> None:
    import subprocess

    from tests.test_judge_autopilot_20261205 import _gate_builder

    autopilot = _setup(tmp_path)
    candidate = autopilot.repo_root / "candidate"
    candidate.mkdir()
    _gate_builder(autopilot, candidate)
    expect = candidate / "data/judge_autopilot/expect.json"
    expect.parent.mkdir(parents=True)
    expect.write_text("R26BK0001\n", encoding="utf-8")
    seen: dict[str, str] = {}

    class _Stop(Exception):
        pass

    def run(command, **_kwargs):
        argv = [str(item) for item in command]
        if any(item.endswith("judge_promote.py") for item in argv):
            seen["expect"] = Path(argv[argv.index("--expect") + 1]).read_text(encoding="utf-8")
            raise _Stop
        return subprocess.CompletedProcess(argv, 0, "", "")

    autopilot._align_candidate_with_main = lambda _repo: None
    autopilot._run = run
    with contextlib.suppress(_Stop):
        autopilot._stage_gate()

    assert seen["expect"] == ""


def test_gate_removes_leftover_untracked_evidence(tmp_path: Path) -> None:
    from tests.test_judge_autopilot_20261205 import (
        _autopilot,
        _candidate_repo,
        _gate_builder,
        _git,
        _promote_runner,
    )

    repo = _candidate_repo(tmp_path)
    autopilot = _autopilot(tmp_path)
    _gate_builder(autopilot, repo)
    leftover = repo / "artifacts/judge_promotion/method_reclass_r2.json"
    leftover.parent.mkdir(parents=True)
    leftover.write_text('{"result": "rejected"}\n', encoding="utf-8")
    _git(repo, "add", "--", "artifacts/judge_promotion/method_reclass_r2.json")
    calls: list[list[str]] = []
    runner, _ = _promote_runner(repo)

    def recording(command, **kwargs):
        argv = [str(item) for item in command]
        if any(item.endswith("judge_promote.py") for item in argv):
            calls.append(_git(repo, "status", "--porcelain").splitlines())
        return runner(command, **kwargs)

    autopilot._runner = recording

    autopilot._stage_gate()

    # 승격 게이트가 돌 때 후보 워크트리에 이전 시도의 증거가 남아 있지 않아야 한다.
    assert calls == [[]]


def _promote_with_empty_expect(tmp_path: Path, monkeypatch, domain: str) -> int:
    import scripts.judge_promote as module
    from tests.test_judge_promote_cli_20261205 import _fake_process, _inputs, _run_cli

    base, candidate, gold, expect = _inputs(tmp_path)
    expect.write_text("", encoding="utf-8")
    _fake_process(monkeypatch)
    monkeypatch.setattr(module, "ARTIFACT_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", tmp_path / "audit.log")
    args = [
        "--domain",
        domain,
        "--base-repo",
        str(base),
        "--candidate-repo",
        str(candidate),
        "--expect",
        str(expect),
        "--work-dir",
        str(tmp_path / "work"),
    ]
    if domain == "method_reclass":
        args += ["--gold", str(gold)]
    return _run_cli(args)


def test_method_reclass_accepts_empty_expect(tmp_path: Path, monkeypatch) -> None:
    # 적격심사 규칙은 낙찰하한율 스냅숏을 바꾸지 않으므로 빈 기대 목록이 정답이다.
    assert _promote_with_empty_expect(tmp_path, monkeypatch, "method_reclass") != 2


def test_copilot_risk_still_rejects_empty_expect(tmp_path: Path, monkeypatch) -> None:
    assert _promote_with_empty_expect(tmp_path, monkeypatch, "copilot_risk") == 2


def test_gate_reports_hook_output_when_evidence_commit_is_rejected(tmp_path: Path) -> None:
    import pytest

    from scripts.judge_autopilot import AutopilotError
    from tests.test_judge_autopilot_20261205 import (
        _autopilot,
        _candidate_repo,
        _gate_builder,
        _promote_runner,
    )

    repo = _candidate_repo(tmp_path)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho capsule-scope-denied >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    autopilot = _autopilot(tmp_path)
    _gate_builder(autopilot, repo)
    runner, _ = _promote_runner(repo)
    autopilot._runner = runner

    # 커밋 훅의 거부 사유가 상태 파일에 남아야 무인 실행의 실패 원인을 알 수 있다.
    with pytest.raises(AutopilotError, match="capsule-scope-denied"):
        autopilot._stage_gate()


def test_evidence_commit_binds_coordinator_capsule_for_evidence_only(tmp_path: Path) -> None:
    from tests.test_judge_autopilot_20261205 import (
        _autopilot,
        _candidate_repo,
        _gate_builder,
        _git,
        _promote_runner,
    )

    repo = _candidate_repo(tmp_path)
    autopilot = _autopilot(tmp_path)
    autopilot.context["run_id"] = "judge-20261206-000000-abc123"
    _gate_builder(autopilot, repo)
    runner, _calls = _promote_runner(repo)
    seen: list[str] = []

    def recording(command, **kwargs):
        seen.append(" ".join(str(item) for item in command))
        return runner(command, **kwargs)

    autopilot._runner = recording

    autopilot._stage_gate()

    capsule_calls = [argv for argv in seen if "coordinator-capsule" in argv]
    # 빌더 Capsule 의 쓰기 범위 밖인 증거 커밋은 증거 한 파일만 허용하는 Capsule 로 한다.
    assert len(capsule_calls) == 1
    assert "--scope artifacts/judge_promotion/method_reclass_r2.json" in capsule_calls[0]
    bound = _git(repo, "config", "--worktree", "--get", "orca.capsule")
    assert bound == ".orca/capsules/coord_evidence-judge-20261206-000000-abc123/capsule.yaml"
    assert (repo / bound).is_file()


def test_shadow_uses_main_repo_text_cache(tmp_path: Path) -> None:
    import subprocess

    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    autopilot.context["builder"] = {"worktree": str(candidate)}
    versions = iter(["r14", "r15"])
    autopilot._read_rule_version = lambda _repo: next(versions)
    autopilot._git_output = lambda *args, **kwargs: "abc"
    seen: list[list[str]] = []

    def run(command, **_kwargs):
        seen.append([str(item) for item in command])
        return subprocess.CompletedProcess(command, 0, "{}", "")

    autopilot._run = run

    autopilot._stage_shadow()

    shadow = next(argv for argv in seen if any(a.endswith("judge_shadow_load.py") for a in argv))
    # 후보 워크트리에는 gitignore 대상 텍스트 캐시가 없어 주 저장소 캐시를 넘겨야 한다.
    cache = Path(shadow[shadow.index("--text-cache") + 1])
    assert cache.is_relative_to(autopilot.repo_root)
    assert not cache.is_relative_to(candidate)
