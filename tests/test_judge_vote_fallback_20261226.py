"""주 투표자가 실패했을 때 예비 투표자가 서로 다른 계열 3개를 채우는지 확인합니다."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

QUOTE = "납품 기한은 계약 체결 후 30일 이내"
PRIMARIES = [
    ("main-a", "fam-a"),
    ("main-b", "fam-b"),
    ("main-c", "fam-c"),
    ("main-d", "fam-d"),
]
RESERVES = [("res-1", "fam-r1"), ("res-2", "fam-r2"), ("res-3", "fam-r3")]


def _key(index: int) -> str:
    return f"method_reclass:R{index:04d}"


def _setup(tmp_path: Path, *, requests: int = 2, reserves: list | None = None) -> Path:
    batch = tmp_path / "batch"
    batch.mkdir()
    (batch / "request.json").write_text(
        json.dumps(
            {
                "schema": "JUDGE_CONSENSUS_REQUEST_V1",
                "response_format": dict.fromkeys(
                    [
                        "model",
                        "family",
                        "code",
                        "candidate_index",
                        "quote",
                        "created_at",
                        "request_key",
                    ],
                    "x",
                ),
                "requests": [
                    {
                        "domain": "method_reclass",
                        "key": f"R{index:04d}",
                        "request_key": _key(index),
                        "rule_version": "r1",
                        "rule_verdict": "undetermined",
                        "allowed_codes": ["qualification", "undetermined"],
                        "candidates": [{"index": 1, "text": QUOTE}],
                    }
                    for index in range(requests)
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reserves = (
        [{"name": name, "family": family, "model": f"v/{name}:free"} for name, family in RESERVES]
        if reserves is None
        else reserves
    )
    (tmp_path / "voters.json").write_text(
        json.dumps(
            {
                "schema": "JUDGE_VOTERS_V1",
                "models": [
                    {"name": name, "family": family, "model": name, "agent": "claude"}
                    for name, family in PRIMARIES
                ],
                "reserves": reserves,
            }
        ),
        encoding="utf-8",
    )
    return batch


def _write_votes(batch: Path, name: str, family: str, count: int = 2) -> None:
    (batch / f"votes_{name}.json").write_text(
        json.dumps(
            [
                {
                    "model": name,
                    "family": family,
                    "request_key": _key(index),
                    "code": "qualification",
                    "candidate_index": 1,
                    "quote": QUOTE,
                    "created_at": "2026-12-26T09:00:00+09:00",
                }
                for index in range(count)
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _done(cmd: list[str], code: int = 0, out: str = "", err: str = ""):
    return subprocess.CompletedProcess(cmd, code, stdout=out, stderr=err)


def _asked_keys(cmd: list[str]) -> list[str]:
    prompt = Path(next(part for part in cmd if part.startswith("@"))[1:]).read_text("utf-8")
    return [item["request_key"] for item in json.loads(prompt.split("요청 데이터:\n", 1)[1])]


def _answers(keys: list[str], **override: Any) -> str:
    return json.dumps(
        [
            {
                "request_key": key,
                "code": "qualification",
                "candidate_index": 1,
                "quote": QUOTE,
                **override,
            }
            for key in keys
        ],
        ensure_ascii=False,
    )


class Runner:
    """주 투표자의 Orca 호출은 실패시키고 pi 호출은 모델별 대본으로 답합니다."""

    def __init__(self, scripts: dict[str, Any] | None = None) -> None:
        self.scripts = scripts or {}
        self.calls: list[tuple[str, list[str]]] = []
        self.timeouts: list[int] = []

    def __call__(self, cmd: list[str], **kwargs: Any):
        if cmd[0] != "pi":
            return _done(cmd, 1, err="orca down")
        model = cmd[cmd.index("--model") + 1].removeprefix("v/").removesuffix(":free")
        keys = _asked_keys(cmd)
        self.calls.append((model, keys))
        self.timeouts.append(kwargs["timeout"])
        assert "--no-tools" in cmd
        assert "--no-session" in cmd
        script = self.scripts.get(model)
        if script is None:
            return _done(cmd, out=f"```json\n{_answers(keys)}\n```")
        return script(cmd, keys)

    def models(self) -> list[str]:
        return [model for model, _ in self.calls]


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.judge_vote_dispatch.time.sleep", lambda _seconds: None)


def _main(tmp_path: Path, runner: Runner, capsys: pytest.CaptureFixture[str]):
    from scripts.judge_vote_dispatch import main

    capsys.readouterr()
    code = main(
        ["batch", "--config", "voters.json", "--run-id", "run_x", "--from", "term_x"],
        command_runner=runner,
        cwd=tmp_path,
    )
    results = json.loads(capsys.readouterr().out)["results"]
    return code, {item["model"]: item for item in results}


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_x")


def test_reserves_are_not_called_when_three_primaries_succeed(tmp_path: Path, capsys) -> None:
    batch = _setup(tmp_path)
    for name, family in PRIMARIES[:3]:
        _write_votes(batch, name, family)
    (batch / "votes_res-1.json").write_text("[]", encoding="utf-8")
    runner = Runner()

    code, _ = _main(tmp_path, runner, capsys)

    assert code == 0
    assert runner.calls == []
    assert not (batch / "votes_res-1.json").exists()


def test_reserves_fill_three_families_in_order(tmp_path: Path, capsys) -> None:
    batch = _setup(tmp_path, requests=8)
    _write_votes(batch, *PRIMARIES[0], count=8)
    runner = Runner()

    code, results = _main(tmp_path, runner, capsys)

    assert code == 0
    assert runner.models() == ["res-1", "res-1", "res-2", "res-2"]
    assert [len(keys) for _, keys in runner.calls] == [6, 2, 6, 2]
    assert results["res-1"]["reserve"] is True
    assert results["main-a"]["reserve"] is False
    assert "res-3" not in results
    votes = json.loads((batch / "votes_res-1.json").read_text("utf-8"))
    assert {(vote["model"], vote["family"]) for vote in votes} == {("res-1", "fam-r1")}
    assert all(vote["created_at"] for vote in votes)
    assert not list(batch.glob(".partial*"))


@pytest.mark.parametrize(
    ("script", "reason", "attempts"),
    [
        (lambda cmd, keys: _done(cmd, 1, err="429 rate limit sk-secret"), "접속 제한", 3),
        (lambda cmd, keys: _done(cmd, 1, err="404 model not found sk-secret"), "없는 모델", 1),
        (lambda cmd, keys: _done(cmd, 124, err="command timed out"), "시간 초과", 3),
        (lambda cmd, keys: _done(cmd, out="I cannot answer sk-secret"), "형식 오류", 3),
        (lambda cmd, keys: _done(cmd, out=_answers(keys[1:])), "1건", 2),
        (lambda cmd, keys: _done(cmd, out=_answers(keys, quote="지어낸 인용문입니다")), "2건", 2),
        (lambda cmd, keys: _done(cmd, out=_answers(keys, code="sk-secret")), "2건", 2),
    ],
)
def test_failing_reserve_moves_to_the_next(
    tmp_path: Path, capsys, script: Any, reason: str, attempts: int
) -> None:
    batch = _setup(tmp_path)
    _write_votes(batch, *PRIMARIES[0])
    _write_votes(batch, *PRIMARIES[1])
    runner = Runner({"res-1": script})

    code, results = _main(tmp_path, runner, capsys)

    assert code == 0
    assert runner.models() == ["res-1"] * attempts + ["res-2"]
    assert results["res-1"]["status"] == "failed"
    assert reason in results["res-1"]["error"]
    assert "sk-secret" not in json.dumps(results)
    assert not (batch / "votes_res-1.json").exists()


def test_only_the_missing_request_is_asked_again(tmp_path: Path, capsys) -> None:
    batch = _setup(tmp_path)
    _write_votes(batch, *PRIMARIES[0])
    _write_votes(batch, *PRIMARIES[1])
    replies = iter([slice(1, None), slice(None)])
    runner = Runner({"res-1": lambda cmd, keys: _done(cmd, out=_answers(keys[next(replies)]))})

    code, _ = _main(tmp_path, runner, capsys)

    assert code == 0
    assert [keys for _, keys in runner.calls] == [[_key(0), _key(1)], [_key(0)]]


def test_exit_one_with_reasons_when_all_reserves_fail(tmp_path: Path, capsys) -> None:
    _setup(tmp_path)

    def fail(cmd: list[str], keys: list[str]):
        return _done(cmd, 1, err="404 not found")

    runner = Runner({name: fail for name, _ in RESERVES})

    code, results = _main(tmp_path, runner, capsys)

    assert code == 1
    assert runner.models() == ["res-1", "res-2", "res-3"]
    assert all(results[name]["error"] == "없는 모델" for name, _ in RESERVES)


def test_all_undetermined_reserve_votes_are_not_counted(tmp_path: Path, capsys) -> None:
    batch = _setup(tmp_path, requests=20)
    _write_votes(batch, *PRIMARIES[0], count=20)
    _write_votes(batch, *PRIMARIES[1], count=20)
    runner = Runner(
        {"res-1": lambda cmd, keys: _done(cmd, out=_answers(keys, code="undetermined"))}
    )

    code, results = _main(tmp_path, runner, capsys)

    assert code == 0
    assert "undetermined" in results["res-1"]["error"]
    assert not (batch / "votes_res-1.json").exists()
    assert results["res-2"]["status"] == "completed"


def test_valid_reserve_votes_are_reused_before_calling(tmp_path: Path, capsys) -> None:
    batch = _setup(tmp_path)
    _write_votes(batch, *PRIMARIES[0])
    _write_votes(batch, *RESERVES[1])
    runner = Runner()

    code, results = _main(tmp_path, runner, capsys)

    assert code == 0
    assert runner.models() == ["res-1"]
    assert results["res-2"]["status"] == "completed"


def test_reserve_total_time_limit_stops_retries(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch

    reserves = [{"name": "res-1", "family": "fam-r1", "model": "v/res-1", "timeout_seconds": 100}]
    batch = _setup(tmp_path, reserves=reserves)
    clock = [0.0]

    def hang(cmd: list[str], keys: list[str]):
        clock[0] += 100
        return _done(cmd, 124)

    runner = Runner({"res-1": hang})
    dispatch_batch(
        batch_dir=batch,
        config_path=tmp_path / "voters.json",
        run_id="run_x",
        cwd=tmp_path,
        command_runner=runner,
        monotonic=lambda: clock[0],
    )

    assert runner.timeouts == [100]


@pytest.mark.parametrize("field", ["name", "family"])
def test_reserve_must_not_overlap_primary(tmp_path: Path, capsys, field: str) -> None:
    reserve = {"name": "res-1", "family": "fam-r1", "model": "v/res-1"}
    reserve[field] = PRIMARIES[0][0 if field == "name" else 1]
    _setup(tmp_path, reserves=[reserve])
    from scripts.judge_vote_dispatch import main

    code = main(
        ["batch", "--config", "voters.json", "--run-id", "run_x", "--from", "term_x"],
        command_runner=Runner(),
        cwd=tmp_path,
    )

    assert code == 2
    assert "중복" in capsys.readouterr().out


def test_timeout_kills_grandchildren(tmp_path: Path) -> None:
    import scripts.judge_vote_dispatch as dispatch

    runner = getattr(dispatch, "_run_process_tree", None)
    assert runner is not None
    marker = tmp_path / "marker"
    child = f"import time, pathlib; time.sleep(3); pathlib.Path({str(marker)!r}).touch()"
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)"
    )
    started = time.monotonic()

    with pytest.raises(subprocess.TimeoutExpired):
        runner([sys.executable, "-c", parent], timeout=1)

    assert time.monotonic() - started < 10
    subprocess.run([sys.executable, "-c", "import time; time.sleep(3.5)"], check=True)
    assert not marker.exists()
