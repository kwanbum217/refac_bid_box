"""판정 자동 실행기 단계 간 연결 e2e.

collect 가 만든 규칙 판정 결과가 gold_prepare 로 넘어가고, 준비된 요청이
gold_vote(모델 호출만 스텁) -> gold_collect -> candidates 까지 실제 파일로
이어지는지 확인한다. 검증 대상은 단계 사이의 입출력 경로와 산출물이며,
DB 조회와 모델 호출만 대체한다.
"""

from __future__ import annotations

import contextlib
import gzip
import importlib
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).parents[1]


def _config(root: Path) -> dict[str, Any]:
    return {
        "domain": "method_reclass",
        "collect_limit": 10,
        "text_cache": "data/text_cache",
        "paths": {
            "state": "data/judge_autopilot/state.json",
            "lock": "data/judge_autopilot/autopilot.lock",
            "work_dir": "data/judge_autopilot/work",
            "candidates": "data/judge_autopilot/rule_candidates.json",
            "attempted": "data/judge_autopilot/attempted.json",
            "gold_batch": "data/judge_autopilot/gold_batch",
            "gold_store": "data/judge_gold",
            "judge_results": "data/judge_autopilot/rule_judge_results.json",
            "gold_results": "data/judge_autopilot/gold_results.json",
            "expect": "data/judge_autopilot/expect.json",
        },
        "builder": {
            "agent": "pi",
            "model": "openrouter/minimax/minimax-m3.1-flash",
            "effort": "high",
            "max_candidates": 3,
        },
        "timeouts": {"command": 30, "builder": 60},
        "deploy": {
            "health_url": "http://127.0.0.1:8000/api/v1/health/ready",
            "restart_command": ["docker", "compose", "restart", "app", "worker"],
            "reindex_command": ["uv", "run", "python", "scripts/sync_search_index.py"],
        },
        "notification": {"webhook_env": "JUDGE_AUTOPILOT_WEBHOOK_URL"},
    }


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_text_cache(cache_dir: Path, bid_no: str, order: str, texts: list[str]) -> None:
    units = [[f"공고문.pdf#쪽 {index + 1}", text] for index, text in enumerate(texts)]
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{bid_no}_{order}.json.gz"
    path.write_bytes(
        gzip.compress(json.dumps({"units": units}, ensure_ascii=False).encode("utf-8"))
    )


def _voters_payload() -> dict[str, Any]:
    return {
        "schema": "JUDGE_VOTERS_V1",
        "timeout_seconds": 60,
        "models": [
            {
                "name": "voter-a",
                "family": "fam-a",
                "agent": "codex",
                "model": "m-a",
                "enabled": True,
            },
            {"name": "voter-b", "family": "fam-b", "agent": "pi", "model": "m-b", "enabled": True},
            {
                "name": "voter-c",
                "family": "fam-c",
                "agent": "opencode",
                "model": "m-c",
                "enabled": True,
            },
        ],
    }


class _FakeSession:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, *_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(scalars=lambda: list(self._rows))

    def get(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _FakeOllama:
    model = "fake-ollama"

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def available(self) -> bool:
        return True

    def generate(self, *_args: Any, **_kwargs: Any) -> str:
        return '{"code": "qualification", "candidate": 1}'


def _fake_dispatch_batch(*, batch_dir: Path, config_path: Path, **_kwargs: Any) -> list[Any]:
    """Orca 워커 대신 세 모델의 투표 파일을 남긴다."""
    batch_dir = Path(batch_dir)
    request_payload = json.loads((batch_dir / "request.json").read_text(encoding="utf-8"))
    voters = json.loads(Path(config_path).read_text(encoding="utf-8"))["models"]
    results: list[Any] = []
    for voter in voters:
        records = []
        for request in request_payload["requests"]:
            candidate = request["candidates"][0]
            records.append(
                {
                    "model": voter["name"],
                    "family": voter["family"],
                    "request_key": request["request_key"],
                    "code": "qualification",
                    "candidate_index": 1,
                    "quote": candidate["text"][:40].strip(),
                    "created_at": "2026-12-06T07:00:00+00:00",
                }
            )
        votes_path = batch_dir / f"votes_{voter['name']}.json"
        _write_json(votes_path, records)
        results.append(
            SimpleNamespace(
                model=voter["name"],
                status="completed",
                task_id=f"task_fake_{voter['name']}",
                dispatch_id=f"dispatch_fake_{voter['name']}",
                votes_path=str(votes_path),
                error=None,
            )
        )
    return results


def _run_script(entry: Any, argv: list[str], script: str, tail: list[str]) -> Any:
    buffer = io.StringIO()
    previous = sys.argv
    sys.argv = [script, *tail]
    try:
        with contextlib.redirect_stdout(buffer):
            code = entry()
    finally:
        sys.argv = previous
    return subprocess.CompletedProcess(argv, int(code or 0), buffer.getvalue(), "")


def _build_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    _write_json(root / "config/judge_voters.json", _voters_payload())
    _write_json(root / "config.json", _config(root))
    for bid_no in ("R26BK00000001", "R26BK00000002"):
        _write_text_cache(
            root / "data/text_cache",
            bid_no,
            "000",
            [
                "조달청 일반용역 적격심사 세부사항은 다음과 같다.",
                "이 공고는 조달청 일반용역 적격심사 세부기준에 따른다.",
            ],
        )
    return root


def _autopilot(root: Path) -> Any:
    from scripts.judge_autopilot import Autopilot

    return Autopilot(
        config_path=root / "config.json",
        repo_root=root,
        runner=None,
        sleeper=lambda _: None,
    )


def _rule_version() -> str:
    from src.app.services.method_reclass_rules import RULE_VERSION

    return str(RULE_VERSION)


def _rows() -> list[Any]:
    rule_version = _rule_version()
    return [
        SimpleNamespace(
            bid_ntce_no="R26BK00000001",
            bid_ntce_ord="000",
            file_id=None,
            verdict="undetermined",
            reason="stored_rule_result",
            standard_name=None,
            standard_issuer=None,
            standard_ref=None,
            rule_key=None,
            pass_score=None,
            quote="",
            location="",
            rule_version=rule_version,
        ),
        SimpleNamespace(
            bid_ntce_no="R26BK00000002",
            bid_ntce_ord="000",
            file_id=None,
            verdict="undetermined",
            reason="stored_rule_result",
            standard_name=None,
            standard_issuer=None,
            standard_ref=None,
            rule_key=None,
            pass_score=None,
            quote="공고문에 적격심사 기준이 있다.",
            location="쪽 1",
            rule_version=rule_version,
        ),
    ]


def _install_fakes(monkeypatch: Any) -> None:
    from src.app import core as app_core
    from src.rag import llm as rag_llm

    monkeypatch.setattr(app_core.db, "SessionLocal", lambda: _FakeSession(_rows()))
    monkeypatch.setattr(rag_llm, "OllamaBackend", _FakeOllama)
    vote_dispatch = importlib.import_module("scripts.judge_vote_dispatch")
    monkeypatch.setattr(vote_dispatch, "dispatch_batch", _fake_dispatch_batch)


def test_collect_to_candidates_chain_uses_real_files(tmp_path: Path, monkeypatch: Any) -> None:
    root = _build_root(tmp_path)
    autopilot = _autopilot(root)
    _install_fakes(monkeypatch)
    review_script = importlib.import_module("scripts.judge_llm_review")
    gold_script = importlib.import_module("scripts.judge_consensus_gold")
    vote_script = importlib.import_module("scripts.judge_vote_dispatch")
    calls: list[list[str]] = []

    def runner(command: Any, **_kwargs: Any) -> Any:
        argv = [str(item) for item in command]
        calls.append(argv)
        if argv[0] == "orca":
            if argv[1:3] == ["orchestration", "run-create"]:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps({"ok": True, "result": {"run": {"id": "run_e2e_20261206"}}}),
                    "",
                )
            raise AssertionError(f"예상하지 못한 orca 명령입니다: {argv}")
        script = next(item for item in argv if item.endswith(".py"))
        tail = argv[argv.index(script) + 1 :]
        if script.endswith("judge_llm_review.py"):
            return _run_script(review_script.main, argv, script, tail)
        if script.endswith("judge_consensus_gold.py"):
            return _run_script(gold_script.main, argv, script, tail)
        if script.endswith("judge_vote_dispatch.py"):
            return _run_script(vote_script.main, argv, script, tail)
        raise AssertionError(f"예상하지 못한 명령입니다: {argv}")

    autopilot._run = runner  # type: ignore[method-assign]
    # 실행기가 sender 를 이미 확정한 상태를 재현한다(앵커 생성은 별도 시험이 본다).
    autopilot.context["orca_sender"] = {"handle": "term_e2e_anchor", "created": False}

    autopilot._stage_collect()
    collect = autopilot.context["collect"]
    assert collect["judge_results_items"] == 2
    assert collect["rule_version"] == _rule_version()
    judge_results_path = autopilot.paths["judge_results"]
    judge_results = json.loads(judge_results_path.read_text(encoding="utf-8"))
    assert set(judge_results["results"]) == {"R26BK00000001:000", "R26BK00000002:000"}
    for entry in judge_results["results"].values():
        assert entry["actual"] == "undetermined"
        assert entry["candidates"], "규칙 근거 후보가 판정 결과에 실려야 합니다"
    assert judge_results["with_candidates"] == 2

    autopilot._stage_gold_prepare()
    keys = json.loads((autopilot.paths["work_dir"] / "gold_keys.json").read_text(encoding="utf-8"))
    assert keys == ["R26BK00000001:000", "R26BK00000002:000"]
    batch_dir = autopilot.paths["gold_batch"]
    request_payload = json.loads((batch_dir / "request.json").read_text(encoding="utf-8"))
    assert len(request_payload["requests"]) == 2
    assert autopilot.context["gold"]["request_count"] == 2

    autopilot._stage_gold_vote()
    vote_commands = [
        argv for argv in calls if any("judge_vote_dispatch.py" in item for item in argv)
    ]
    assert vote_commands, "투표 단계가 실행되어야 합니다"
    assert "--batch-dir" not in vote_commands[0]
    # 실행기가 만든 Run 과 sender 를 그대로 넘겨야 task-create 가 성립한다.
    assert vote_commands[0][vote_commands[0].index("--run-id") + 1] == "run_e2e_20261206"
    assert vote_commands[0][vote_commands[0].index("--from") + 1] == "term_e2e_anchor"
    assert str(batch_dir) in vote_commands[0]
    assert len(list(batch_dir.glob("votes_*.json"))) == 3

    autopilot._stage_gold_collect()
    gold_results = json.loads(autopilot.paths["gold_results"].read_text(encoding="utf-8"))
    assert len(gold_results["cases"]) == 2
    assert all(case["actual"] == "undetermined" for case in gold_results["cases"])
    assert all(case["expected"] == "qualification" for case in gold_results["cases"])

    autopilot._stage_candidates()
    selected = autopilot.context["selected_candidates"]
    assert selected
    assert selected[0]["count"] == 2


def test_collect_fails_when_judge_results_missing(tmp_path: Path, monkeypatch: Any) -> None:
    from scripts.judge_autopilot import AutopilotError

    root = _build_root(tmp_path)
    autopilot = _autopilot(root)
    _install_fakes(monkeypatch)

    def runner(command: Any, **_kwargs: Any) -> Any:
        output_dir = autopilot.paths["work_dir"] / "collect"
        output_dir.mkdir(parents=True, exist_ok=True)
        candidates = output_dir / "rule_candidates_method_reclass_r14.json"
        _write_json(candidates, [])
        runtime = output_dir / "method_reclass_r14.jsonl"
        runtime.write_text("", encoding="utf-8")
        payload = {
            "rule_version": "r14",
            "rule_candidates_path": str(candidates),
            "runtime_path": str(runtime),
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    autopilot._run = runner  # type: ignore[method-assign]

    with pytest.raises(AutopilotError, match="규칙 판정 결과"):
        autopilot._stage_collect()


def test_gold_prepare_reports_no_candidates_when_requests_empty(
    tmp_path: Path,
) -> None:
    from scripts.judge_autopilot import NoWorkError

    root = _build_root(tmp_path)
    autopilot = _autopilot(root)
    _write_json(
        autopilot.paths["judge_results"], {"results": {"notice-1": {"actual": "undetermined"}}}
    )
    autopilot.context["collect"] = {"rule_version": "r14"}

    def runner(command: Any, **_kwargs: Any) -> Any:
        return subprocess.CompletedProcess(command, 0, json.dumps({"request_count": 0}), "")

    autopilot._run = runner  # type: ignore[method-assign]

    with pytest.raises(NoWorkError, match="no_candidates"):
        autopilot._stage_gold_prepare()


def _drop_text_cache(root: Path, *bid_nos: str) -> None:
    for bid_no in bid_nos:
        (root / "data/text_cache" / f"{bid_no}_000.json.gz").unlink()


def _collect_only_runner(autopilot: Any) -> Any:
    review_script = importlib.import_module("scripts.judge_llm_review")

    def runner(command: Any, **_kwargs: Any) -> Any:
        argv = [str(item) for item in command]
        script = next(item for item in argv if item.endswith(".py"))
        tail = argv[argv.index(script) + 1 :]
        if script.endswith("judge_llm_review.py"):
            return _run_script(review_script.main, argv, script, tail)
        raise AssertionError(f"예상하지 못한 명령입니다: {argv}")

    return runner


def test_collect_fails_when_all_text_cache_unusable(tmp_path: Path, monkeypatch: Any) -> None:
    root = _build_root(tmp_path)
    _drop_text_cache(root, "R26BK00000001", "R26BK00000002")
    autopilot = _autopilot(root)
    _install_fakes(monkeypatch)
    autopilot._run = _collect_only_runner(autopilot)  # type: ignore[method-assign]

    state = autopilot.run()

    assert state["status"] == "failed"
    assert state["current_stage"] == "collect"
    stage = state["stages"]["collect"]
    assert stage["status"] == "failed"
    assert "텍스트 캐시" in stage["reason"]
    assert "missing=2" in stage["reason"]


def test_collect_continues_when_some_text_cache_unusable(tmp_path: Path, monkeypatch: Any) -> None:
    root = _build_root(tmp_path)
    _drop_text_cache(root, "R26BK00000001")
    autopilot = _autopilot(root)
    _install_fakes(monkeypatch)
    autopilot._run = _collect_only_runner(autopilot)  # type: ignore[method-assign]

    autopilot._stage_collect()

    collect = autopilot.context["collect"]
    assert collect.get("cache_states") == {
        "ok": 1,
        "missing": 1,
        "corrupt": 0,
        "bad_format": 0,
        "not_used": 0,
    }
    assert collect.get("cache_unusable") == 1
    assert collect["judge_results_items"] == 2
