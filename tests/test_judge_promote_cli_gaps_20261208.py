"""판정 승격 CLI 거부·예외 분기 보강 시험(2026-12-08).

기존 시험(tests/test_judge_promote_cli_20261205.py)이 덮지 않은 입력 검증·거부·
예외 분기를 합성 입력으로 고정한다. 운영 DB·네트워크·하위 프로세스·운영 승격은
사용하지 않으며, 하위 프로세스는 monkeypatch 로 대체한다.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

import scripts.judge_promote as module
from src.app.services.judge.evaluate import PromotionValidationError


def _rule_source(repo: Path, domain: str, version: str = "r1") -> Path:
    if domain == "method_reclass":
        source = repo / "src/app/services/method_reclass_rules.py"
    else:
        source = repo / "src/app/services/copilot/risk_scan.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(f'RULE_VERSION = "{version}"\n', encoding="utf-8")
    return source


def _checkout(root: Path, name: str, *, version: str = "r1") -> Path:
    repo = root / name
    repo.mkdir(parents=True, exist_ok=True)
    _rule_source(repo, "method_reclass", version)
    _rule_source(repo, "copilot_risk", version)
    return repo


def _gold(repo: Path, cases: list[dict[str, Any]] | None = None, *, texts: bool = True) -> Path:
    gold = repo / "data/judge_expect/raw_results.json"
    gold.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        cases
        if cases is not None
        else [{"code": "R", "bid_no": "R0", "ord": "1", "verdict": "qualification"}]
    )
    gold.write_text(json.dumps(payload), encoding="utf-8")
    if texts:
        (gold.parent / "texts").mkdir()
    return gold


def _expect(path: Path, text: str = "R0\n") -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _patch_outputs(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(module, "ARTIFACT_DIR", root / "artifacts")
    monkeypatch.setattr(module, "AUDIT_LOG_PATH", root / "audit.log")


def _fake_run_subprocess(
    monkeypatch: pytest.MonkeyPatch,
    *,
    stdout: str = "",
    writes_dump: bool = True,
) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake(command: list[str], **kwargs: Any) -> Any:
        argv = [str(item) for item in command]
        calls.append(argv)
        if "dump" in argv:
            if writes_dump:
                target = Path(argv[argv.index("--output") + 1])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("snapshot", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "ok", "")
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    monkeypatch.setattr(module, "_run_subprocess", fake)
    return calls


def _install_git(
    monkeypatch: pytest.MonkeyPatch, *, changed_files: tuple[str, ...] = ()
) -> list[list[str]]:
    """_git_changed_files 가 쓰는 git 명령과 스냅숏 dump 명령만 성공시키는 가짜 실행기."""
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        argv = [str(item) for item in command]
        calls.append(argv)
        if argv[0] != "git":
            if "dump" in argv:
                target = argv[argv.index("--output") + 1]
                Path(target).parent.mkdir(parents=True, exist_ok=True)
                Path(target).write_text("snapshot", encoding="utf-8")
                return subprocess.CompletedProcess(argv, 0, "ok", "")
            if "diff" in argv:
                return subprocess.CompletedProcess(argv, 0, "{}", "")
            raise AssertionError(f"예상하지 않은 하위 프로세스: {argv}")
        if argv[1:3] == ["rev-parse", "--abbrev-ref"]:
            return subprocess.CompletedProcess(argv, 0, "candidate\n", "")
        if argv[1:3] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, "cand0001\n", "")
        if argv[-1].endswith("^{tree}"):
            return subprocess.CompletedProcess(argv, 0, "tree0001\n", "")
        if argv[1:3] == ["status", "--porcelain"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1:4] == ["rev-parse", "--verify", "HEAD^{commit}"]:
            cwd = Path(str(kwargs.get("cwd") or ""))
            sha = "base0001" if cwd.name == "base" else "cand0001"
            return subprocess.CompletedProcess(argv, 0, f"{sha}\n", "")
        if argv[1:3] == ["cat-file", "-e"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1:3] == ["merge-base", "--is-ancestor"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1:4] == ["diff", "--name-only", "--no-renames"]:
            lines = "".join(f"{path}\n" for path in changed_files)
            return subprocess.CompletedProcess(argv, 0, lines, "")
        raise AssertionError(f"예상하지 않은 git 명령: {argv}")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return calls


def _run_cli(args: list[str]) -> int:
    return module.main(args)


def test_missing_checkout_path_is_rejected_without_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    candidate = _checkout(tmp_path, "candidate", version="r2")
    expect = _expect(tmp_path / "expect.txt")
    _patch_outputs(monkeypatch, tmp_path)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(tmp_path / "missing-base"),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(_gold(candidate)),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert "체크아웃 경로가 존재하지 않습니다" in capsys.readouterr().err
    # 규칙 버전을 읽기 전 실패이므로 증거 파일을 남기지 않는다.
    assert not (tmp_path / "artifacts").exists()


def test_missing_expect_file_is_rejected_without_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    _patch_outputs(monkeypatch, tmp_path)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(tmp_path / "missing-expect.txt"),
            "--gold",
            str(_gold(base)),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert "--expect 파일이 없습니다" in capsys.readouterr().err
    assert not (tmp_path / "artifacts").exists()


def test_unreadable_expect_file_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    expect = _expect(tmp_path / "expect.txt")
    _patch_outputs(monkeypatch, tmp_path)
    original_read_text = Path.read_text
    target = expect.resolve()

    def broken_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if Path(self).resolve() == target:
            raise OSError("시험용 읽기 실패")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", broken_read_text)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(_gold(base)),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert "--expect 파일을 읽을 수 없습니다" in capsys.readouterr().err


def test_empty_expect_is_rejected_for_copilot_risk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    expect = _expect(tmp_path / "expect.txt", text="")
    _patch_outputs(monkeypatch, tmp_path)

    code = _run_cli(
        [
            "--domain",
            "copilot_risk",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert "--expect 파일이 비어 있습니다" in capsys.readouterr().err
    evidence = json.loads((tmp_path / "artifacts" / "copilot_risk_r2.json").read_text("utf-8"))
    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["subprocess_failed"]


def test_method_domain_requires_gold_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    expect = _expect(tmp_path / "expect.txt")
    _patch_outputs(monkeypatch, tmp_path)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert "적격심사 승격에는 --gold 파일이 필요합니다" in capsys.readouterr().err


def test_missing_gold_file_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    expect = _expect(tmp_path / "expect.txt")
    _patch_outputs(monkeypatch, tmp_path)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(tmp_path / "missing-gold.json"),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert "--gold 파일이 없습니다" in capsys.readouterr().err


def test_gold_with_malformed_case_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    gold = base / "data/judge_expect/raw_results.json"
    gold.parent.mkdir(parents=True, exist_ok=True)
    gold.write_text("[1]\n", encoding="utf-8")
    expect = _expect(tmp_path / "expect.txt")
    _patch_outputs(monkeypatch, tmp_path)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert "정답 파일의 사례 형식이 올바르지 않습니다" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "규칙 버전을 읽을 수 없습니다"),
        ("RULE_VERSION = \n", "규칙 버전을 읽을 수 없습니다"),
        ("RULE_VERSION = 3\n", "RULE_VERSION 상수를 찾을 수 없습니다"),
        ("RULE_VERSION: str = 'r2'\n", "RULE_VERSION 상수를 찾을 수 없습니다"),
        ("OTHER = 'r2'\n", "RULE_VERSION 상수를 찾을 수 없습니다"),
    ],
    ids=["missing_source", "syntax_error", "non_string", "ann_assign", "other_constant"],
)
def test_unreadable_rule_version_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    content: str | None,
    message: str,
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    source = candidate / "src/app/services/method_reclass_rules.py"
    if content is None:
        source.unlink()
    else:
        source.write_text(content, encoding="utf-8")
    expect = _expect(tmp_path / "expect.txt")
    _patch_outputs(monkeypatch, tmp_path)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(_gold(base)),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / "artifacts").exists()


def test_gold_inside_candidate_nested_in_base_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(base, "candidate", version="r2")
    gold = _gold(candidate)
    expect = _expect(tmp_path / "expect.txt")
    _patch_outputs(monkeypatch, tmp_path)
    _install_git(monkeypatch)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--work-dir",
            str(tmp_path / "work"),
            "--json",
        ]
    )

    assert code == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["result"] == "rejected"
    assert printed["rejection_reasons"] == ["gold_outside_base"]


def test_method_gate_rejects_missing_texts_and_forwards_as_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    gold = _gold(base, texts=False)
    expect = _expect(tmp_path / "expect.txt")
    _patch_outputs(monkeypatch, tmp_path)
    calls = _install_git(monkeypatch)

    code = _run_cli(
        [
            "--domain",
            "method_reclass",
            "--base-repo",
            str(base),
            "--candidate-repo",
            str(candidate),
            "--expect",
            str(expect),
            "--gold",
            str(gold),
            "--as-of",
            "2026-01-02",
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert code == 2
    assert "정답 텍스트 디렉터리가 없습니다" in capsys.readouterr().err
    dumps = [argv for argv in calls if "dump" in argv]
    assert len(dumps) == 2
    assert all("--as-of" in argv for argv in dumps)
    assert all(argv[argv.index("--as-of") + 1] == "2026-01-02" for argv in dumps)


def test_git_output_rejects_empty_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        module,
        "_run_subprocess",
        lambda command, **kwargs: subprocess.CompletedProcess(list(command), 0, "", ""),
    )

    with pytest.raises(module.PromotionInputError, match="git 출력이 비어 있습니다"):
        module._git_output(Path("."), "rev-parse", "HEAD")


def test_gold_relative_paths_returns_none_outside_base(tmp_path: Path) -> None:
    base = _checkout(tmp_path, "base")
    outside = _gold(tmp_path / "outside")

    assert module._gold_relative_paths(base, [outside]) is None


def test_candidate_change_validation_rejects_unresolvable_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _checkout(tmp_path, "base")
    candidate = _checkout(tmp_path, "candidate", version="r2")
    outside = _gold(tmp_path / "outside")
    monkeypatch.setattr(module, "_git_changed_files", lambda *args: [])

    assert module._validate_candidate_changes(base, candidate, [outside]) == (
        module.REJECTION_GOLD_OUTSIDE_BASE,
        [],
    )


def test_gold_case_key_reads_key_and_rejects_missing_identity(tmp_path: Path) -> None:
    assert module._gold_case_key({"key": "a|b|1"}, 0, tmp_path / "gold.json") == "a|b|1"
    with pytest.raises(module.PromotionInputError, match="키를 읽을 수 없습니다"):
        module._gold_case_key({"verdict": "qualification"}, 0, tmp_path / "gold.json")


def test_expected_label_reads_expected_and_gold_label() -> None:
    assert module._expected_label({"expected": "hold"}) == "hold"
    assert module._expected_label({"gold_label": "positive"}) == "positive"
    assert module._expected_label({"verdict": "false_positive_candidate"}) == "negative"


def test_build_gold_comparison_rejects_broken_gold(tmp_path: Path) -> None:
    report = tmp_path / "candidate_eval.json"
    report.write_text(json.dumps({"errors": []}), encoding="utf-8")
    output = tmp_path / "comparison.json"
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(module.PromotionInputError, match="정답 파일 JSON을 읽을 수 없습니다"):
        module._build_gold_comparison(broken, {"errors": []}, output)

    not_list = tmp_path / "not_list.json"
    not_list.write_text(json.dumps({"cases": {"a": 1}}), encoding="utf-8")
    with pytest.raises(module.PromotionInputError, match="사례 형식이 올바르지 않습니다"):
        module._build_gold_comparison(not_list, {"errors": []}, output)

    item = tmp_path / "item.json"
    item.write_text(json.dumps([1]), encoding="utf-8")
    with pytest.raises(module.PromotionInputError, match="정답 항목 형식이 올바르지 않습니다"):
        module._build_gold_comparison(item, {"errors": []}, output)


def test_build_gold_comparison_rejects_non_mapping_error_entry(tmp_path: Path) -> None:
    gold = tmp_path / "gold.json"
    gold.write_text(json.dumps([{"key": "a|b|1"}]), encoding="utf-8")

    with pytest.raises(PromotionValidationError) as exc:
        module._build_gold_comparison(gold, {"errors": ["bad"]}, tmp_path / "out.json")

    assert exc.value.reason == "malformed_eval"


def test_build_gold_comparison_prefers_eval_source_then_gold_source(tmp_path: Path) -> None:
    gold = tmp_path / "gold.json"
    gold.write_text(
        json.dumps(
            [
                {"key": "a|b|1", "verdict": "qualification"},
                {"key": "c|d|2", "expected": "hold", "source": "gold-source"},
                {"key": "e|f|3", "verdict": "mention_only"},
            ]
        ),
        encoding="utf-8",
    )
    report = {
        "errors": [
            {
                "code": "a",
                "bid_no": "b",
                "ord": "1",
                "engine_label": "negative",
                "source": "eval-source",
            }
        ]
    }
    output = tmp_path / "comparison.json"

    module._build_gold_comparison(gold, report, output)

    cases = json.loads(output.read_text(encoding="utf-8"))["cases"]
    assert cases[0] == {
        "key": "a|b|1",
        "expected": "positive",
        "actual": "negative",
        "source": "eval-source",
    }
    assert cases[1] == {
        "key": "c|d|2",
        "expected": "hold",
        "actual": "hold",
        "source": "gold-source",
    }
    assert cases[2] == {"key": "e|f|3", "expected": "negative", "actual": "negative"}


def test_parse_json_output_rejects_invalid_or_non_object() -> None:
    with pytest.raises(module.PromotionInputError, match="JSON을 해석할 수 없습니다"):
        module._parse_json_output("{broken", "method snapshot diff")
    with pytest.raises(module.PromotionInputError, match="JSON 형식이 올바르지 않습니다"):
        module._parse_json_output("[1]", "method snapshot diff")


def test_read_json_rejects_non_object(tmp_path: Path) -> None:
    path = tmp_path / "payload.json"
    path.write_text("[1]", encoding="utf-8")

    with pytest.raises(module.PromotionInputError, match="JSON 형식이 올바르지 않습니다"):
        module._read_json(path)


def _copilot_payload() -> dict[str, Any]:
    return {
        "input_keys": {
            "matched": True,
            "before_count": 1,
            "after_count": 1,
            "only_before": [],
            "only_after": [],
        },
        "expect": {
            "provided": True,
            "expected_keys": 1,
            "intended": 0,
            "unintended": [],
            "unintended_count": 0,
        },
    }


def _copilot_variants() -> list[tuple[str, dict[str, Any]]]:
    variants: list[tuple[str, dict[str, Any]]] = []

    payload = _copilot_payload()
    payload.pop("input_keys")
    variants.append(("missing_input_keys", payload))

    variants.append(("input_keys_not_object", {**_copilot_payload(), "input_keys": []}))

    payload = _copilot_payload()
    payload.pop("expect")
    variants.append(("missing_expect", payload))

    payload = _copilot_payload()
    payload["expect"] = {"provided": True}
    variants.append(("missing_expect_field", payload))

    payload = _copilot_payload()
    payload["expect"]["unintended"] = "nope"
    variants.append(("unintended_not_list", payload))

    payload = _copilot_payload()
    payload["expect"]["unintended"] = ["nope"]
    variants.append(("unintended_item_not_object", payload))

    payload = _copilot_payload()
    payload["expect"]["provided"] = False
    variants.append(("provided_not_true", payload))

    payload = _copilot_payload()
    payload["expect"]["expected_keys"] = -1
    variants.append(("negative_expected_keys", payload))

    payload = _copilot_payload()
    payload["expect"]["intended"] = True
    variants.append(("boolean_intended", payload))

    payload = _copilot_payload()
    payload["expect"]["unintended_count"] = 2
    variants.append(("unintended_count_mismatch", payload))

    payload = _copilot_payload()
    payload["expect"]["expected_keys"] = 0
    variants.append(("zero_expected_keys", payload))

    payload = _copilot_payload()
    payload["input_keys"]["matched"] = "yes"
    variants.append(("matched_not_boolean", payload))

    payload = _copilot_payload()
    payload["input_keys"]["before_count"] = True
    variants.append(("boolean_before_count", payload))

    payload = _copilot_payload()
    payload["input_keys"]["after_count"] = -1
    variants.append(("negative_after_count", payload))

    payload = _copilot_payload()
    payload["input_keys"]["after_count"] = 2
    variants.append(("sample_count_mismatch", payload))

    payload = _copilot_payload()
    payload["input_keys"]["only_before"] = "nope"
    variants.append(("only_before_not_list", payload))

    payload = _copilot_payload()
    payload["input_keys"]["only_before"] = ["R9"]
    variants.append(("matched_vs_input_diff_mismatch", payload))
    return variants


@pytest.mark.parametrize(
    "payload",
    [variant for _name, variant in _copilot_variants()],
    ids=[name for name, _variant in _copilot_variants()],
)
def test_copilot_gate_rejects_malformed_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    _fake_run_subprocess(monkeypatch, stdout=json.dumps(payload))

    with pytest.raises(PromotionValidationError) as exc:
        module._run_copilot_gates(
            base_repo=tmp_path / "base",
            candidate_repo=tmp_path / "candidate",
            expect=tmp_path / "expect.txt",
            as_of=None,
            work_dir=tmp_path / "work",
        )

    assert exc.value.reason == "malformed_diff"


def test_copilot_gate_forwards_as_of_to_both_mode_dumps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_run_subprocess(monkeypatch, stdout=json.dumps(_copilot_payload()))

    baseline, snapshot_diff = module._run_copilot_gates(
        base_repo=tmp_path / "base",
        candidate_repo=tmp_path / "candidate",
        expect=tmp_path / "expect.txt",
        as_of="2026-01-02",
        work_dir=tmp_path / "work",
    )

    dumps = [argv for argv in calls if "dump" in argv]
    assert len(dumps) == 4  # on/off 각각 기준·후보 스냅숏
    assert all("--as-of" in argv and "2026-01-02" in argv for argv in dumps)
    assert baseline == tmp_path / "work" / "risk_baseline_on.tsv"
    assert snapshot_diff == tmp_path / "work" / "risk_diff.json"
    assert json.loads(snapshot_diff.read_text("utf-8"))["expect"]["provided"] is True
