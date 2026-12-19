"""판정 승격 게이트 기준 수정 시험 (2026-12-19).

두 기준을 검증합니다:
1. 기준·후보 판정 덤프가 같은 공고 집합으로 고정됨 (--keys-input)
2. 정답 회귀는 기준이 맞힌 사례를 후보가 틀릴 때만 셈

새 심볼은 시험 함수 안에서 import 하거나 getattr 로 확인해 기준 코드에서 수집 오류를
만들지 않습니다. DB·네트워크 없이 임시 파일만 사용합니다.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_json(path: Path, payload: Any) -> Path:
    return _write_text(path, json.dumps(payload, ensure_ascii=False))


def _confusion() -> dict[str, dict[str, int]]:
    return {
        "positive": {"positive": 3, "negative": 1, "hold": 0},
        "negative": {"positive": 1, "negative": 4, "hold": 0},
        "hold": {"positive": 0, "negative": 0, "hold": 2},
    }


def _snapshot_payload(
    *,
    unexpected: list[str] | None = None,
    missing: list[str] | None = None,
    content_changed: list[dict[str, str]] | None = None,
    only_before: list[dict[str, str]] | None = None,
    only_after: list[dict[str, str]] | None = None,
    candidate_window: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "counts": {"changed_notices": 0},
        "changed_notices": [],
        "content_changed": content_changed or [],
        "only_before": only_before or [],
        "only_after": only_after or [],
        "expect": {
            "matched": not unexpected and not missing,
            "expected_count": 1,
            "changed_count": 0,
            "unexpected": unexpected or [],
            "missing": missing or [],
        },
    }
    if candidate_window is not None:
        payload["candidate_window"] = candidate_window
    return payload


def _snapshot_tsv(rows: list[tuple[str, str]], block_code: str = "") -> str:
    lines = [
        "\t".join(
            [
                "scope",
                "rule_id",
                "block_code",
                "bid_ntce_no",
                "bid_ntce_ord",
                "dminstt_cd",
                "dminstt_nm",
            ]
        )
    ]
    for notice_no, notice_ord in rows:
        lines.append(
            "\t".join(
                [
                    "PPS_DEFAULT",
                    "R_PPS",
                    block_code,
                    notice_no,
                    notice_ord,
                    "A",
                    "기관A",
                ]
            )
        )
    return "\n".join(lines) + "\n"


def _keys_from_file(path: Path) -> list[tuple[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    keys: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line.strip():
            continue
        columns = line.split("\t")
        keys.append((columns[0], columns[1]))
    return keys


def test_read_keys_parses_snapshot_header_columns(tmp_path: Path) -> None:
    """스냅샷 TSV 처럼 다른 열이 섞여도 머리글 이름으로 공고 키를 읽어야 합니다."""
    from scripts import judge_snapshot_diff as script

    read_keys = getattr(script, "read_keys", None)
    assert read_keys is not None, "judge_snapshot_diff.read_keys 가 필요합니다"
    snapshot = tmp_path / "baseline.tsv"
    script.write_snapshot(
        snapshot,
        [
            {
                "scope": "PPS_DEFAULT",
                "rule_id": "R_PPS",
                "block_code": "",
                "bid_ntce_no": "R26BK0001",
                "bid_ntce_ord": "00",
                "dminstt_cd": "A",
                "dminstt_nm": "기관A",
            },
            {
                "scope": "PPS_DEFAULT",
                "rule_id": "R_PPS",
                "block_code": "",
                "bid_ntce_no": "R26BK0002",
                "bid_ntce_ord": "01",
                "dminstt_cd": "A",
                "dminstt_nm": "기관A",
            },
        ],
    )

    assert read_keys(snapshot) == [("R26BK0001", "00"), ("R26BK0002", "01")]


def test_dump_keys_input_filters_by_keys_without_window_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--keys-input 덤프는 기간 창 대신 공고 키로만 거르는 질의를 실행해야 합니다."""
    from scripts import judge_snapshot_diff as script

    class _FakeResult:
        def mappings(self) -> _FakeResult:
            return self

        def all(self) -> list[Any]:
            return []

        def close(self) -> None:
            return None

        def __iter__(self) -> Any:
            return iter([])

    class _FakeConnection:
        def __init__(self) -> None:
            self.statements: list[tuple[str, dict[str, Any]]] = []

        def execute(self, statement: Any, params: Any = None) -> _FakeResult:
            self.statements.append((str(statement), dict(params or {})))
            return _FakeResult()

        def execution_options(self, **_kwargs: Any) -> _FakeConnection:
            return self

        def __enter__(self) -> _FakeConnection:
            return self

        def __exit__(self, *exc_info: Any) -> bool:
            return False

    class _FakeEngine:
        def __init__(self, connection: _FakeConnection) -> None:
            self._connection = connection

        def connect(self) -> _FakeConnection:
            return self._connection

    connection = _FakeConnection()
    records = script.collect_judgments(
        months=12,
        category="Servc",
        method_code="",
        engine=_FakeEngine(connection),  # type: ignore[arg-type]
        keys=[("R26BK0001", "00"), ("R26BK0002", "01")],
    )

    assert records == []
    key_queries = [
        (sql, params)
        for sql, params in connection.statements
        if ":no_0" in sql and "bid_announcements" in sql
    ]
    assert key_queries, "공고 키 필터 질의가 필요합니다"
    _sql, params = key_queries[0]
    assert params["no_0"] == "R26BK0001"
    assert params["ord_0"] == "00"
    assert params["no_1"] == "R26BK0002"
    assert params["ord_1"] == "01"
    assert params["window_from"].year < 2000
    assert params["window_end"].year > 2100


def test_dump_keys_input_cli_forwards_each_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """dump CLI 의 --keys-input 이 키 목록을 그대로 collect_judgments 에 넘겨야 합니다."""
    from scripts import judge_snapshot_diff as script

    keys_file = _write_text(
        tmp_path / "keys.tsv", "bid_ntce_no\tbid_ntce_ord\nR26BK0001\t00\nR26BK0002\t01\n"
    )
    captured: dict[str, Any] = {}

    def fake_collect(**kwargs: Any) -> list[dict[str, Any]]:
        captured.update(kwargs)
        return []

    monkeypatch.setattr(script, "collect_judgments", fake_collect)
    output = tmp_path / "snapshot.tsv"
    try:
        code = script.main(["dump", "--output", str(output), "--keys-input", str(keys_file)])
    except SystemExit as exc:
        pytest.fail(f"dump CLI 가 --keys-input 을 받지 못했습니다: {exc}")
    assert code == 0
    assert captured.get("keys") == [("R26BK0001", "00"), ("R26BK0002", "01")]


def test_method_gates_dump_candidate_with_baseline_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """후보 덤프가 기준 덤프 파일을 --keys-input 으로 받고 비교 결과를 쌍으로 만들어야 합니다."""
    from scripts import judge_promote as promote

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    gold = _write_json(
        tmp_path / "gold.json",
        {
            "cases": [
                {
                    "code": "R25",
                    "bid_no": "BK0001",
                    "ord": "00",
                    "expected": "qualification",
                    "source": "human",
                }
            ]
        },
    )
    (tmp_path / "texts").mkdir()
    expect = _write_text(tmp_path / "expect.txt", "")
    base_repo = tmp_path / "base_repo"
    candidate_repo = tmp_path / "candidate_repo"
    base_repo.mkdir()
    candidate_repo.mkdir()
    commands: list[tuple[list[str], Path]] = []

    def fake_run(
        command: Any, *, cwd: Path, accepted_returncodes: Any = (0,)
    ) -> subprocess.CompletedProcess[str]:
        argv = [str(token) for token in command]
        commands.append((argv, cwd))
        if "diff" in argv:
            payload = _snapshot_payload()
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")
        if "eval_method_reclass_rules.py" in " ".join(argv):
            output = Path(argv[argv.index("--out") + 1])
            errors: list[dict[str, str]] = []
            if cwd == base_repo:
                errors = [
                    {
                        "code": "R25",
                        "bid_no": "BK0001",
                        "ord": "00",
                        "engine_label": "not_qualification",
                    }
                ]
            _write_json(output, {"errors": errors})
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        output = Path(argv[argv.index("--output") + 1])
        if "--keys-input" in argv:
            keys = _keys_from_file(Path(argv[argv.index("--keys-input") + 1]))
        else:
            keys = [("R25BK0001", "00")]
        output.write_text(_snapshot_tsv(keys), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(promote, "_run_subprocess", fake_run)

    baseline, diff_path, _eval_reports, comparison_paths = promote._run_method_gates(
        base_repo=base_repo,
        candidate_repo=candidate_repo,
        gold_paths=(gold,),
        expect=expect,
        as_of="2026-12-19",
        work_dir=work_dir,
    )

    assert baseline == work_dir / "method_baseline.tsv"
    assert diff_path == work_dir / "method_diff.json"
    dump_commands = [
        (argv, cwd)
        for argv, cwd in commands
        if "judge_snapshot_diff.py" in " ".join(argv) and "dump" in argv
    ]
    final_base_argv = next(
        argv
        for argv, cwd in dump_commands
        if cwd == base_repo
        and argv[argv.index("--output") + 1] == str(work_dir / "method_baseline.tsv")
    )
    final_candidate_argv = next(
        argv
        for argv, cwd in dump_commands
        if cwd == candidate_repo
        and argv[argv.index("--output") + 1] == str(work_dir / "method_candidate.tsv")
    )
    union_keys = work_dir / "method_union_keys.tsv"
    assert final_base_argv[final_base_argv.index("--keys-input") + 1] == str(union_keys)
    assert final_candidate_argv[final_candidate_argv.index("--keys-input") + 1] == str(union_keys)
    assert _keys_from_file(union_keys) == [("R25BK0001", "00")]
    assert len(comparison_paths) == 1
    base_comparison, candidate_comparison = comparison_paths[0]
    base_cases = json.loads(base_comparison.read_text(encoding="utf-8"))["cases"]
    candidate_cases = json.loads(candidate_comparison.read_text(encoding="utf-8"))["cases"]
    assert base_cases[0]["actual"] == "not_qualification"
    assert candidate_cases[0]["actual"] == "qualification"


def test_candidate_new_notice_is_audited_and_reported_in_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """기준 덤프 이후 후보에만 추가된 공고도 같은 집합으로 덤프·감사됩니다."""
    from scripts import judge_promote as promote
    from src.app.services.judge.evaluate import (
        ConfusionMatrix,
        PromotionRequest,
        evaluate,
    )

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    gold = _write_json(tmp_path / "gold.json", [{"key": "R25BK0001", "source": "human"}])
    base_comparison = _write_json(
        tmp_path / "base_comparison.json",
        {"cases": [{"key": "R25BK0001", "expected": "qualification", "actual": "qualification"}]},
    )
    candidate_comparison = _write_json(
        tmp_path / "candidate_comparison.json",
        {"cases": [{"key": "R25BK0001", "expected": "qualification", "actual": "qualification"}]},
    )
    (tmp_path / "texts").mkdir()
    expect = _write_text(tmp_path / "expect.txt", "")
    base_repo = tmp_path / "base_repo"
    candidate_repo = tmp_path / "candidate_repo"
    base_repo.mkdir()
    candidate_repo.mkdir()
    new_content_changed = {
        "bid_ntce_no": "R25BK0002",
        "bid_ntce_ord": "00",
        "changes": {"block_code": {"before": "", "after": "MANUAL_EVALUATION"}},
    }

    def fake_run(
        command: Any, *, cwd: Path, accepted_returncodes: Any = (0,)
    ) -> subprocess.CompletedProcess[str]:
        argv = [str(token) for token in command]
        if "diff" in argv:
            payload = _snapshot_payload(
                unexpected=["R25BK0002"],
                content_changed=[new_content_changed],
            )
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")
        if "eval_method_reclass_rules.py" in " ".join(argv):
            output = Path(argv[argv.index("--out") + 1])
            _write_json(output, {"errors": []})
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        output = Path(argv[argv.index("--output") + 1])
        if "--keys-input" in argv:
            keys = _keys_from_file(Path(argv[argv.index("--keys-input") + 1]))
        elif output.name == "method_baseline_window.tsv":
            keys = [("R25BK0001", "00")]
        else:
            keys = [("R25BK0001", "00"), ("R25BK0002", "00")]
        block_code = "MANUAL_EVALUATION" if cwd == candidate_repo and "--keys-input" in argv else ""
        output.write_text(_snapshot_tsv(keys, block_code=block_code), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(promote, "_run_subprocess", fake_run)

    baseline, diff_path, _eval_reports, _comparison_paths = promote._run_method_gates(
        base_repo=base_repo,
        candidate_repo=candidate_repo,
        gold_paths=(gold,),
        expect=expect,
        as_of="2026-12-19",
        work_dir=work_dir,
    )

    assert baseline == work_dir / "method_baseline.tsv"
    payload = json.loads(diff_path.read_text(encoding="utf-8"))
    assert "candidate_window" in payload, "후보 창 신규 공고 메타데이터가 필요합니다"
    window = payload["candidate_window"]
    assert window["new_count"] == 1
    assert window["new_keys"] == [{"bid_ntce_no": "R25BK0002", "bid_ntce_ord": "00"}]
    assert [item["bid_ntce_no"] for item in payload["content_changed"]] == ["R25BK0002"]
    union_keys = work_dir / "method_union_keys.tsv"
    assert _keys_from_file(union_keys) == [("R25BK0001", "00"), ("R25BK0002", "00")]

    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            baseline_snapshot=baseline,
            gold_paths=(gold,),
            gold_comparison_paths=((base_comparison, candidate_comparison),),
            snapshot_diff=diff_path,
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
        )
    )
    new_check = next(
        check for check in evidence["checks"] if check["id"] == "candidate_new_notices"
    )
    assert new_check["count"] == 1
    assert new_check["result"] == "ok"
    snapshot_check = next(
        check for check in evidence["checks"] if check["id"] == "snapshot_unexpected"
    )
    assert snapshot_check["count"] == 1
    assert snapshot_check["result"] == "not_met"
    assert evidence["result"] == "rejected"
    assert "snapshot_unexpected" in evidence["rejection_reasons"]


def test_missing_base_eval_report_rejects_promotion(tmp_path: Path) -> None:
    """기준 평가 결과 파일이 누락되면 승격이 조용히 통과하지 않고 거부됩니다."""
    from src.app.services.judge.evaluate import (
        ConfusionMatrix,
        PromotionRequest,
        evaluate,
    )

    gold = _write_json(tmp_path / "gold.json", [{"key": "R25BK0001", "source": "human"}])
    base_comparison = _write_json(
        tmp_path / "base_comparison.json",
        {"cases": [{"key": "R25BK0001", "expected": "qualification", "actual": "qualification"}]},
    )
    candidate_comparison = _write_json(
        tmp_path / "candidate_comparison.json",
        {"cases": [{"key": "R25BK0001", "expected": "qualification", "actual": "qualification"}]},
    )
    candidate_eval = _write_json(
        tmp_path / "candidate_eval.json",
        {
            "counts": {"records": 1, "dev": 1, "holdout": 0},
            "splits": {
                "all": {
                    "records": 1,
                    "confusion": {
                        "positive": {"positive": 1, "negative": 0, "hold": 0},
                        "negative": {"positive": 0, "negative": 0, "hold": 0},
                        "hold": {"positive": 0, "negative": 0, "hold": 0},
                    },
                    "metrics": {
                        "true_positive": 0,
                        "false_positive": 0,
                        "false_negative": 0,
                        "true_negative": 0,
                        "gold_positive": 0,
                        "predicted_positive": 0,
                        "precision": None,
                        "recall": None,
                    },
                }
            },
            "by_code": {},
            "by_split_code": {},
            "errors": [],
        },
    )
    snapshot = _write_json(tmp_path / "diff.json", _snapshot_payload())
    baseline = _write_text(tmp_path / "baseline.tsv", "bid_ntce_no\tverdict\n")

    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            baseline_snapshot=baseline,
            gold_paths=(gold,),
            gold_comparison_paths=((base_comparison, candidate_comparison),),
            eval_report_paths=((tmp_path / "missing_base_eval.json", candidate_eval),),
            snapshot_diff=snapshot,
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
        )
    )

    malformed = next(check for check in evidence["checks"] if check["id"] == "malformed_eval")
    assert malformed["result"] == "not_met"
    assert evidence["result"] == "rejected"
    assert "malformed_eval" in evidence["rejection_reasons"]


def test_snapshot_data_drift_is_not_rejected(tmp_path: Path) -> None:
    """(a) 덤프 사이 공고 추가·삭제만 있으면 데이터 변동으로 분리하고 거부하지 않습니다."""
    from src.app.services.judge.evaluate import (
        ConfusionMatrix,
        PromotionRequest,
        evaluate,
    )

    gold = _write_json(tmp_path / "gold.json", [{"key": "R25BK0001", "source": "human"}])
    comparison = _write_json(
        tmp_path / "comparison.json",
        {"cases": [{"key": "R25BK0001", "expected": "qualification", "actual": "qualification"}]},
    )
    snapshot = _write_json(
        tmp_path / "diff.json",
        _snapshot_payload(
            unexpected=["R25BK0001", "R25BK0002"],
            only_before=[{"bid_ntce_no": "R25BK0001", "bid_ntce_ord": "00"}],
            only_after=[{"bid_ntce_no": "R25BK0002", "bid_ntce_ord": "00"}],
        ),
    )
    baseline = _write_text(tmp_path / "baseline.tsv", "bid_ntce_no\tverdict\n")

    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            baseline_snapshot=baseline,
            gold_paths=(gold,),
            gold_comparison_paths=(comparison,),
            snapshot_diff=snapshot,
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
        )
    )

    snapshot_check = next(
        check for check in evidence["checks"] if check["id"] == "snapshot_unexpected"
    )
    assert snapshot_check["count"] == 0
    assert snapshot_check["result"] == "ok"
    drift_check = next(
        check for check in evidence["checks"] if check["id"] == "snapshot_data_drift"
    )
    assert drift_check["count"] == 2
    assert drift_check["result"] == "ok"
    assert evidence["result"] == "promoted"
    assert evidence["rejection_reasons"] == []


def test_content_change_is_still_rejected_even_when_listed_as_drift(tmp_path: Path) -> None:
    """(b) 내용이 바뀐 공고 1건은 데이터 변동 목록에 섞여 있어도 거부 사유로 남습니다."""
    from src.app.services.judge.evaluate import (
        ConfusionMatrix,
        PromotionRequest,
        evaluate,
    )

    gold = _write_json(tmp_path / "gold.json", [{"key": "R25BK0001", "source": "human"}])
    comparison = _write_json(
        tmp_path / "comparison.json",
        {
            "cases": [
                {"key": "R25BK0001", "expected": "qualification", "actual": "not_qualification"}
            ]
        },
    )
    snapshot = _write_json(
        tmp_path / "diff.json",
        _snapshot_payload(
            unexpected=["R25BK0001"],
            content_changed=[
                {
                    "bid_ntce_no": "R25BK0001",
                    "bid_ntce_ord": "00",
                    "changes": {"block_code": {"before": "", "after": "MANUAL_EVALUATION"}},
                }
            ],
            only_after=[{"bid_ntce_no": "R25BK0001", "bid_ntce_ord": "00"}],
        ),
    )
    baseline = _write_text(tmp_path / "baseline.tsv", "bid_ntce_no\tverdict\n")

    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            baseline_snapshot=baseline,
            gold_paths=(gold,),
            gold_comparison_paths=(comparison,),
            snapshot_diff=snapshot,
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
        )
    )

    snapshot_check = next(
        check for check in evidence["checks"] if check["id"] == "snapshot_unexpected"
    )
    assert snapshot_check["count"] == 1
    assert snapshot_check["result"] == "not_met"
    assert "snapshot_unexpected" in evidence["rejection_reasons"]


def _method_request(
    tmp_path: Path,
    *,
    gold_cases: list[dict[str, str]],
    base_cases: list[dict[str, str]],
    candidate_cases: list[dict[str, str]],
    snapshot_payload: dict[str, Any] | None = None,
) -> Any:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest

    gold = _write_json(tmp_path / "gold.json", gold_cases)
    base_comparison = _write_json(tmp_path / "base_comparison.json", {"cases": base_cases})
    candidate_comparison = _write_json(
        tmp_path / "candidate_comparison.json", {"cases": candidate_cases}
    )
    snapshot = _write_json(tmp_path / "diff.json", snapshot_payload or _snapshot_payload())
    baseline = _write_text(tmp_path / "baseline.tsv", "bid_ntce_no\tverdict\n")
    return PromotionRequest(
        domain="method_reclass",
        rule_version="r15",
        base_version="r14",
        branch="b",
        commit="c",
        baseline_snapshot=baseline,
        gold_paths=(gold,),
        gold_comparison_paths=((base_comparison, candidate_comparison),),
        snapshot_diff=snapshot,
        base_confusion=ConfusionMatrix(_confusion()),
        candidate_confusion=ConfusionMatrix(_confusion()),
    )


def test_pre_existing_gold_miss_is_not_regression(tmp_path: Path) -> None:
    """(c) 기준·후보가 모두 틀린 정답 사례는 회귀가 아니라 기존 미정답으로 기록됩니다."""
    from src.app.services.judge.evaluate import evaluate

    evidence = evaluate(
        _method_request(
            tmp_path,
            gold_cases=[{"key": "R25BK0001", "source": "human"}],
            base_cases=[
                {"key": "R25BK0001", "expected": "qualification", "actual": "not_qualification"}
            ],
            candidate_cases=[
                {"key": "R25BK0001", "expected": "qualification", "actual": "not_qualification"}
            ],
        )
    )

    gold_check = next(check for check in evidence["checks"] if check["id"] == "gold_regression")
    assert gold_check["count"] == 0
    assert gold_check["result"] == "ok"
    pre_check = next(
        check for check in evidence["checks"] if check["id"] == "pre_existing_gold_miss"
    )
    assert pre_check["count"] == 1
    assert evidence["result"] == "promoted"


def test_base_only_correct_is_rejected_as_gold_regression(tmp_path: Path) -> None:
    """(d) 기준이 맞힌 정답 사례를 후보가 틀리면 회귀로 거부합니다."""
    from src.app.services.judge.evaluate import evaluate

    evidence = evaluate(
        _method_request(
            tmp_path,
            gold_cases=[{"key": "R25BK0001", "source": "human"}],
            base_cases=[
                {"key": "R25BK0001", "expected": "qualification", "actual": "qualification"}
            ],
            candidate_cases=[
                {"key": "R25BK0001", "expected": "qualification", "actual": "not_qualification"}
            ],
        )
    )

    gold_check = next(check for check in evidence["checks"] if check["id"] == "gold_regression")
    assert gold_check["count"] == 1
    assert gold_check["result"] == "not_met"
    assert evidence["result"] == "rejected"
    assert "gold_regression" in evidence["rejection_reasons"]


def test_candidate_only_correct_is_gold_fixed_not_regression(tmp_path: Path) -> None:
    """기준이 틀리고 후보가 맞힌 사례는 gold_fixed 로 기록되고 회귀에 들지 않습니다."""
    from src.app.services.judge.evaluate import evaluate

    evidence = evaluate(
        _method_request(
            tmp_path,
            gold_cases=[{"key": "R25BK0001", "source": "human"}],
            base_cases=[
                {"key": "R25BK0001", "expected": "qualification", "actual": "not_qualification"}
            ],
            candidate_cases=[
                {"key": "R25BK0001", "expected": "qualification", "actual": "qualification"}
            ],
        )
    )

    gold_check = next(check for check in evidence["checks"] if check["id"] == "gold_regression")
    assert gold_check["count"] == 0
    fixed_check = next(check for check in evidence["checks"] if check["id"] == "gold_fixed")
    assert fixed_check["count"] == 1
    assert evidence["result"] == "promoted"


def test_legacy_single_comparison_path_keeps_old_regression_count(tmp_path: Path) -> None:
    """하위 호환: 단일 비교 파일만 주어지면 기존처럼 expected·actual 불일치를 셉니다."""
    from src.app.services.judge.evaluate import (
        ConfusionMatrix,
        PromotionRequest,
        evaluate,
    )

    gold = _write_json(tmp_path / "gold.json", [{"key": "R25BK0001", "source": "human"}])
    comparison = _write_json(
        tmp_path / "comparison.json",
        {
            "cases": [
                {"key": "R25BK0001", "expected": "qualification", "actual": "not_qualification"}
            ]
        },
    )
    snapshot = _write_json(tmp_path / "diff.json", _snapshot_payload())
    baseline = _write_text(tmp_path / "baseline.tsv", "bid_ntce_no\tverdict\n")

    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            baseline_snapshot=baseline,
            gold_paths=(gold,),
            gold_comparison_paths=(comparison,),
            snapshot_diff=snapshot,
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
        )
    )

    gold_check = next(check for check in evidence["checks"] if check["id"] == "gold_regression")
    assert gold_check["count"] == 1
    assert evidence["result"] == "rejected"
