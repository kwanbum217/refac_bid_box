"""Astra 리뷰와 감사의 수정 방법·해소 조건과 remedies 출력을 확인한다."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from tests import test_astra_audit_20261228 as audit_kit
from tests import test_astra_run_20261228 as run_kit

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sign_verdict(repo: Path, record: dict[str, object]) -> dict[str, object]:
    from scripts import orca_run_verification as verification_records
    from scripts.orchestration import astra_gate_check

    key = verification_records._signing_key(repo, create=True)
    assert key is not None
    signed = copy.deepcopy(record)
    signed["signature"] = astra_gate_check.compute_verdict_signature(signed, key)
    return signed


def _verdict_record(
    commit: str,
    *,
    blocking: list[dict[str, object]] | None = None,
    advisory: list[dict[str, object]] | None = None,
    task_id: str = "task_astra_test",
) -> dict[str, object]:
    blocking_items = list(blocking or [])
    return {
        "schema": "ASTRA_GATE_VERDICT_V1",
        "reviewed_commit": commit,
        "base_commit": "0" * 40,
        "task_id": task_id,
        "model": "gpt-6.3-astra",
        "effort": "high",
        "verdict": "blocked" if blocking_items else "approved",
        "blocking": blocking_items,
        "advisory": list(advisory or []),
        "unverified": [],
        "wrong_if": [],
        "attempt": 1,
        "decided_at": "2026-12-28T01:00:00Z",
        "signature": "",
    }


def _write_verdict(repo: Path, commit: str, record: dict[str, object]) -> Path:
    path = repo / "data" / "orchestration" / "verdicts" / f"{commit}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _gate_evidence() -> dict[str, object]:
    return {
        "commit": "a" * 40,
        "base_commit": "b" * 40,
        "spec": {"objective": "목표"},
        "verification": [],
        "test_diff": "",
        "production_diff": "",
        "has_ml": False,
    }


def test_schemas_require_remedy_and_resolved_when_strings() -> None:
    verdict_schema = json.loads(
        (REPO_ROOT / "scripts" / "orchestration" / "astra_verdict.schema.json").read_text(
            encoding="utf-8"
        )
    )
    audit_schema = json.loads(
        (REPO_ROOT / "scripts" / "orchestration" / "astra_audit.schema.json").read_text(
            encoding="utf-8"
        )
    )
    verdict_items = [
        verdict_schema["properties"]["blocking"]["items"],
        verdict_schema["properties"]["advisory"]["items"],
        audit_schema["properties"]["findings"]["items"],
    ]
    for item_schema in verdict_items:
        properties = item_schema["properties"]
        required = set(item_schema["required"])
        for field in ("remedy", "resolved_when"):
            assert properties[field] == {"type": "string"}
            assert field in required
        assert set(properties) == required


def test_gate_and_audit_prompts_require_remedy_and_resolved_when() -> None:
    from scripts.orchestration import astra_run

    gate_prompt = astra_run._build_gate_prompt(_gate_evidence(), None)
    audit_prompt = astra_run._build_audit_prompt(
        area="orchestration",
        commit="a" * 40,
        targets=[("src/app.py", 3)],
        context_files=[],
        known_text=None,
        note_text=None,
    )
    needles = (
        "remedy 는 고칠 파일과 함수",
        "함께 고칠 호출자",
        "쓰지 말아야 할 방법",
        "추천하는 하나",
        "그 이유",
        "코드 전체를 대신 써 주지 않으며",
        "확실하지 않은 부분은 추측이라고 적는다",
        "resolved_when 은 고치기 전에는 실패하고 고친 뒤에는 통과해야 하는 입력과 기대 결과",
    )
    for needle in needles:
        assert needle in gate_prompt
        assert needle in audit_prompt


def test_gate_keeps_remedy_and_resolved_when_verbatim_and_reports_missing(
    tmp_path: Path,
) -> None:
    repo_data = run_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    commit = str(repo_data["commit"])
    sessions = tmp_path / "sessions"
    run_kit._write_session(sessions, "seed", five=10.0, weekly=10.0)
    remedy = "scripts/app.py 의 value() 를 고치고\n호출자도 함께 고친다 $HOME `그대로`"
    resolved_when = "tests/test_app.py -k value 가 고치기 전 실패, 고친 뒤 통과"
    fake = run_kit._set_fake(
        run_kit._make_fake(tmp_path, sessions),
        output=run_kit._gate_output(
            commit,
            verdict="blocked",
            blocking=[
                {
                    "file": "src/app.py",
                    "line": 2,
                    "claim": "값이 바뀐다",
                    "evidence": "src/app.py:2",
                    "remedy": remedy,
                    "resolved_when": resolved_when,
                }
            ],
            advisory=[
                {
                    "file": "src/app.py",
                    "line": 3,
                    "claim": "권고 지적",
                    "evidence": "근거",
                },
                {
                    "file": "src/app.py",
                    "line": 4,
                    "claim": "빈 칸 지적",
                    "evidence": "근거",
                    "remedy": "   ",
                    "resolved_when": "\n",
                },
            ],
        ),
    )
    result = run_kit._run_astra(run_kit._gate_args(repo_data, tmp_path, fake, sessions), repo)
    assert result.returncode == 24, result.stdout + result.stderr
    record = json.loads(
        (run_kit._runtime_dir(repo_data) / "verdicts" / f"{commit}.json").read_text(
            encoding="utf-8"
        )
    )
    assert record["verdict"] == "blocked"
    assert record["blocking"][0]["remedy"] == remedy
    assert record["blocking"][0]["resolved_when"] == resolved_when
    assert record["advisory"][0]["remedy"] == ""
    assert record["advisory"][0]["resolved_when"] == ""
    assert record["advisory"][1]["remedy"] == ""
    assert record["advisory"][1]["resolved_when"] == ""
    assert "수정 방법 없음: 2, 3" in result.stdout
    last_line = result.stdout.strip().splitlines()[-1]
    assert "remedies" in last_line
    assert f"--commit {commit}" in last_line

    from scripts.orchestration import astra_gate_check

    verified, reason = astra_gate_check.verify_verdict_signature(repo, record)
    assert verified, reason
    tampered = copy.deepcopy(record)
    tampered["blocking"][0]["remedy"] = "바뀐 수정 방법"
    verified, _reason = astra_gate_check.verify_verdict_signature(repo, tampered)
    assert not verified


def test_gate_blocking_without_remedy_stays_blocked_exit_24_and_alerts(
    tmp_path: Path,
) -> None:
    repo_data = run_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    commit = str(repo_data["commit"])
    sessions = tmp_path / "sessions"
    run_kit._write_session(sessions, "seed", five=10.0, weekly=10.0)
    fake = run_kit._set_fake(
        run_kit._make_fake(tmp_path, sessions),
        output=run_kit._gate_output(
            commit,
            verdict="blocked",
            blocking=[
                {
                    "file": "src/app.py",
                    "line": 2,
                    "claim": "수정 방법 없는 차단",
                    "evidence": "src/app.py:2",
                },
                {
                    "file": "src/app.py",
                    "line": 3,
                    "claim": "빈 칸 차단",
                    "evidence": "src/app.py:3",
                    "remedy": "",
                    "resolved_when": "",
                },
            ],
        ),
    )
    result = run_kit._run_astra(run_kit._gate_args(repo_data, tmp_path, fake, sessions), repo)
    assert result.returncode == 24, result.stdout + result.stderr
    record = json.loads(
        (run_kit._runtime_dir(repo_data) / "verdicts" / f"{commit}.json").read_text(
            encoding="utf-8"
        )
    )
    assert record["verdict"] == "blocked"
    assert len(record["blocking"]) == 2
    for item in record["blocking"]:
        assert item["remedy"] == ""
        assert item["resolved_when"] == ""
    assert "수정 방법 없음: 1, 2" in result.stdout
    assert "remedies" in result.stdout.strip().splitlines()[-1]


def test_audit_stores_remedy_and_resolved_when_and_reports_missing(tmp_path: Path) -> None:
    repo_data = audit_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    commit = str(repo_data["commit"])
    sessions = tmp_path / "sessions"
    audit_kit._write_session(sessions, "seed", five=10.0, weekly=10.0)
    remedy = "src/app.py 의 value() 반환을 고치고\n호출자도 고친다"
    resolved_when = "value() 가 2 를 반환하면 통과한다"
    fake = audit_kit._set_fake(
        audit_kit._make_fake(tmp_path),
        sessions,
        output=audit_kit._audit_output(
            findings=[
                audit_kit._finding(remedy=remedy, resolved_when=resolved_when),
                audit_kit._finding(claim="두 번째 지적", remedy="", resolved_when=""),
            ]
        ),
    )
    result = audit_kit._run_astra(
        audit_kit._audit_args(repo_data, fake, sessions, paths=["src/app.py"]), repo
    )
    assert result.returncode == 0, result.stdout + result.stderr
    out_path = repo / "data" / "orchestration" / "audits" / f"orchestration-{commit[:12]}.json"
    record = json.loads(out_path.read_text(encoding="utf-8"))
    assert record["findings"][0]["remedy"] == remedy
    assert record["findings"][0]["resolved_when"] == resolved_when
    assert record["findings"][1]["remedy"] == ""
    assert record["findings"][1]["resolved_when"] == ""
    assert "수정 방법 없음: 2" in result.stdout


def test_gate_rereview_prompt_has_resolved_when_but_not_previous_remedy(
    tmp_path: Path,
) -> None:
    repo_data = run_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    sessions = tmp_path / "sessions"
    run_kit._write_session(sessions, "seed", five=10.0, weekly=10.0)
    previous_commit = "1" * 40
    previous = _sign_verdict(
        repo,
        _verdict_record(
            previous_commit,
            blocking=[
                {
                    "file": "src/old.py",
                    "line": 7,
                    "claim": "PREV_BLOCK_CLAIM",
                    "evidence": "PREV_BLOCK_EVIDENCE",
                    "remedy": "PREV_REMEDY_SECRET",
                    "resolved_when": "PREV_RESOLVED_CONDITION",
                }
            ],
        ),
    )
    _write_verdict(repo, previous_commit, previous)
    fake = run_kit._set_fake(
        run_kit._make_fake(tmp_path, sessions),
        output=run_kit._gate_output(str(repo_data["commit"])),
    )
    result = run_kit._run_astra(run_kit._gate_args(repo_data, tmp_path, fake, sessions), repo)
    assert result.returncode == 0, result.stdout + result.stderr
    prompt = Path(str(fake["prompt_file"])).read_text(encoding="utf-8")
    assert "PREV_BLOCK_CLAIM" in prompt
    assert "PREV_BLOCK_EVIDENCE" in prompt
    assert "PREV_RESOLVED_CONDITION" in prompt
    assert "PREV_REMEDY_SECRET" not in prompt
    assert "다른 방법으로 고쳐도 문제가 사라졌으면 해소로 본다" in prompt


def test_remedies_prints_verbatim_supports_single_line_and_checks_signature(
    tmp_path: Path,
) -> None:
    repo_data = run_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    commit = str(repo_data["commit"])
    remedy = "scripts/a.py 의 fix() 를 고치고\n둘째 줄 $HOME `그대로`"
    resolved_when = "tests/test_x.py 가 실패하다가 통과한다"
    record = _sign_verdict(
        repo,
        _verdict_record(
            commit,
            blocking=[
                {
                    "file": "scripts/a.py",
                    "line": 7,
                    "claim": "값이 바뀐다",
                    "evidence": "scripts/a.py:7 근거",
                    "remedy": remedy,
                    "resolved_when": resolved_when,
                }
            ],
            advisory=[
                {
                    "file": "scripts/b.py",
                    "line": 9,
                    "claim": "옛 지적",
                    "evidence": "옛 근거",
                }
            ],
        ),
    )
    orchestration_dir = repo / "data" / "orchestration"
    orchestration_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = orchestration_dir / "ledger.jsonl"
    ledger_before = (
        json.dumps(
            {
                "recorded_at": "2026-12-28T00:00:00Z",
                "task_id": "sentinel",
                "role": "gate",
                "verdict": "blocked",
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    ledger_path.write_text(ledger_before, encoding="utf-8")
    verdicts_dir = orchestration_dir / "verdicts"
    path = _write_verdict(repo, commit, record)
    files_before = sorted(item.name for item in verdicts_dir.iterdir())
    result = run_kit._run_astra(["remedies", "--repo", str(repo), "--commit", commit], repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "차단" in result.stdout
    assert "권고" in result.stdout
    assert "scripts/a.py:7" in result.stdout
    assert "값이 바뀐다" in result.stdout
    assert "scripts/a.py:7 근거" in result.stdout
    assert remedy in result.stdout
    assert resolved_when in result.stdout
    assert "수정 방법 없음" in result.stdout
    assert "옛 지적" in result.stdout
    assert ledger_path.read_text(encoding="utf-8") == ledger_before
    assert sorted(item.name for item in verdicts_dir.iterdir()) == files_before
    assert not (orchestration_dir / "astra.lock").exists()

    single = run_kit._run_astra(
        ["remedies", "--repo", str(repo), "--commit", commit, "--single-line"], repo
    )
    assert single.returncode == 0, single.stdout + single.stderr
    normal_body = result.stdout[:-1] if result.stdout.endswith("\n") else result.stdout
    single_body = single.stdout[:-1] if single.stdout.endswith("\n") else single.stdout
    assert "\n" not in single_body
    assert single_body == (normal_body.replace("\r\n", " ").replace("\r", " ").replace("\n", " "))
    assert remedy.replace("\n", " ") in single_body

    tampered = copy.deepcopy(record)
    tampered["blocking"][0]["resolved_when"] = "변조된 해소 조건"
    path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    failed = run_kit._run_astra(["remedies", "--repo", str(repo), "--commit", commit], repo)
    assert failed.returncode == 2
    missing = run_kit._run_astra(["remedies", "--repo", str(repo), "--commit", "f" * 40], repo)
    assert missing.returncode == 2
    assert ledger_path.read_text(encoding="utf-8") == ledger_before
    assert sorted(item.name for item in verdicts_dir.iterdir()) == files_before


def test_remedies_accepts_old_verdict_without_new_fields(tmp_path: Path) -> None:
    repo_data = run_kit._make_repo(tmp_path)
    repo = Path(str(repo_data["repo"]))
    commit = "2" * 40
    old = _sign_verdict(
        repo,
        _verdict_record(
            commit,
            blocking=[
                {
                    "file": "scripts/old.py",
                    "line": 3,
                    "claim": "옛 차단 지적",
                    "evidence": "옛 차단 근거",
                }
            ],
        ),
    )
    _write_verdict(repo, commit, old)
    result = run_kit._run_astra(["remedies", "--repo", str(repo), "--commit", commit], repo)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "옛 차단 지적" in result.stdout
    assert "옛 차단 근거" in result.stdout
    assert "수정 방법 없음" in result.stdout


def test_gate_check_accepts_old_and_new_issue_fields_and_rejects_bad_types(
    tmp_path: Path,
) -> None:
    from scripts.orchestration import astra_gate_check

    old_item = {"file": "src/a.py", "line": 1, "claim": "c", "evidence": "e"}
    new_item = {**old_item, "remedy": "r", "resolved_when": "w", "file": "src/a.py"}
    assert astra_gate_check.is_valid_issue_list([])
    assert astra_gate_check.is_valid_issue_list([old_item])
    assert astra_gate_check.is_valid_issue_list([new_item])
    assert not astra_gate_check.is_valid_issue_list([{**old_item, "remedy": 3}])
    assert not astra_gate_check.is_valid_issue_list([{**old_item, "resolved_when": None}])
    assert not astra_gate_check.is_valid_issue_list([{"file": "x"}])

    old_record = _verdict_record("a" * 40, blocking=[old_item])
    old_record["signature"] = "placeholder"
    new_record = _verdict_record("a" * 40, blocking=[new_item])
    new_record["signature"] = "placeholder"
    valid, reason = astra_gate_check.validate_verdict_shape(old_record)
    assert valid, reason
    valid, reason = astra_gate_check.validate_verdict_shape(new_record)
    assert valid, reason
    bad_record = _verdict_record("a" * 40, blocking=[{**old_item, "remedy": 3}])
    bad_record["signature"] = "placeholder"
    valid, _reason = astra_gate_check.validate_verdict_shape(bad_record)
    assert not valid

    repo = Path(str(run_kit._make_repo(tmp_path)["repo"]))
    signed_new = _sign_verdict(repo, new_record)
    verified, reason = astra_gate_check.verify_verdict_signature(repo, signed_new)
    assert verified, reason
    tampered = copy.deepcopy(signed_new)
    tampered["blocking"][0]["remedy"] = "다른 수정 방법"
    verified, reason = astra_gate_check.verify_verdict_signature(repo, tampered)
    assert not verified
    assert reason
    signed_old = _sign_verdict(repo, old_record)
    verified, reason = astra_gate_check.verify_verdict_signature(repo, signed_old)
    assert verified, reason
