"""Intent 반례 필수와 완료 보고 결정 필드 계약 시험 (2026-12-27)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import orca_taskctl
from scripts.summarize_worker_done import summarize_worker_report

ACCEPTANCE = "acceptance:\n  - 후보가 규칙 표에 반영된다.\n"
COUNTER = "counterexamples:\n  - 다른 말이 섞인 문장은 계속 표시한다.\n"
DESIGN = "design_decisions:\n  - none(기존 구조를 그대로 써서 물을 것이 없었다)\n"
CHECKLIST = "review_checklist:\n  - id: a\n    question: q\n    defect_when: yes\n    how: h\n"
NEW_FIELDS = ("decisions_made", "irreversible_changes", "missing_access")


def _expand(tmp_path: Path, body: str, folder: str = ".orca/intents", role: str = "builder"):
    intent = tmp_path / folder / "intent.yaml"
    intent.parent.mkdir(parents=True, exist_ok=True)
    intent.write_text(
        f"role: {role}\nobjective: 대상 과업\nindustry_scope: core4\n"
        f"scope:\n  - src/app/services/x.py\n{body}",
        encoding="utf-8",
    )
    out = tmp_path / "capsule.yaml"
    code = orca_taskctl.main(["expand", "--intent", str(intent), "--out", str(out)])
    return code, out


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (COUNTER, "acceptance"),
        (ACCEPTANCE, "counterexamples"),
        ("risk: high\n" + ACCEPTANCE + COUNTER, "design_decisions"),
    ],
)
def test_operational_builder_without_required_field_is_rejected(tmp_path, capsys, body, field):
    code, out = _expand(tmp_path, body)
    assert code == 2
    assert field in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize(
    "value",
    [
        "counterexamples: []",
        'counterexamples:\n  - ""',
        'counterexamples:\n  - "   "',
        "counterexamples:\n  - none",
        "counterexamples:\n  - none()",
        "counterexamples:\n  - None ( )",
        "counterexamples:\n  - none() # 나중에",
        "counterexamples: none()",
        "counterexamples: [none()]",
        "counterexamples:\n  - none(todo)",
        "counterexamples: >\n  none()",
        "counterexamples:\n  - 다른 말은 계속 표시한다.\n  - none()",
    ],
)
def test_empty_counterexample_values_are_rejected(tmp_path, value):
    code, _ = _expand(tmp_path, ACCEPTANCE + value + "\n")
    assert code == 2


def test_none_is_not_an_acceptance_criterion(tmp_path):
    code, _ = _expand(tmp_path, "acceptance:\n  - none(해당 없음이 아니다)\n" + COUNTER)
    assert code == 2


CONTENTLESS = (
    "<이유>",
    "<reason>",
    "<이유> <항목>",
    "`<이유>`.",
    "없음",
    "없음.",
    "해당 없음",
    "해당없음",
    "해당  없음!",
    "해당 사항 없음",
    '"해당 없음"',
    "'없음'。",
    "사유",
    "이유:",
    "REASON",
)


@pytest.mark.parametrize("template", ["{}", "none({})", "None ( {} )."])
@pytest.mark.parametrize("word", CONTENTLESS)
def test_contentless_counterexample_values_are_rejected(tmp_path, capsys, word, template):
    value = template.format(word)
    code, out = _expand(tmp_path, f"{ACCEPTANCE}counterexamples:\n  - {value}\n")
    assert code == 2
    assert "none(<이유>) 에 실제 이유를 적" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize("word", ["<합격 기준>", "해당 없음", "사유"])
def test_contentless_acceptance_and_design_values_are_rejected(tmp_path, word):
    code, _ = _expand(tmp_path, f"acceptance:\n  - {word}\n{COUNTER}")
    assert code == 2
    body = f"risk: high\n{ACCEPTANCE}{COUNTER}design_decisions:\n  - none({word})\n"
    code, _ = _expand(tmp_path, body)
    assert code == 2


@pytest.mark.parametrize(
    "value",
    [
        "승인 기록이 없는 병합은 통과하면 안 된다",
        "none(문서만 고쳐 동작 변화가 없음)",
        "해당 없음 표시가 사라지면 안 된다",
        "<br> 태그가 본문에서 지워지면 안 된다",
        "none(이유 칸은 바꾸지 않는다)",
    ],
)
def test_meaningful_sentences_with_none_words_are_accepted(tmp_path, value):
    code, _ = _expand(tmp_path, f"{ACCEPTANCE}counterexamples:\n  - {value}\n")
    assert code == 0


@pytest.mark.parametrize("folder", [".orca/intents", "fixtures"])
def test_values_are_carried_into_capsule(tmp_path, folder):
    long_case = "경계 사례 " + "가" * 700 + " 끝표시"
    body = (
        "risk: high\n"
        + ACCEPTANCE
        + f'counterexamples:\n  - "{long_case}"\n  - none(두 번째는 해당 없음)\n'
        + DESIGN
    )
    code, out = _expand(tmp_path, body, folder=folder)
    assert code == 0
    capsule = out.read_text(encoding="utf-8")
    parse = orca_taskctl.parse_capsule_list
    assert parse(capsule, "counterexamples") == [long_case, "none(두 번째는 해당 없음)"]
    assert parse(capsule, "design_decisions") == ["none(기존 구조를 그대로 써서 물을 것이 없었다)"]


@pytest.mark.parametrize(
    ("folder", "role", "body"),
    [
        (".orca/intents", "reviewer", CHECKLIST),
        ("fixtures", "builder", ""),
    ],
)
def test_reviewer_and_non_operational_intents_are_not_blocked(tmp_path, folder, role, body):
    code, _ = _expand(tmp_path, body, folder=folder, role=role)
    assert code == 0


def test_coordinator_capsule_and_rework_do_not_need_new_fields(tmp_path):
    out = tmp_path / "coord.yaml"
    args = ["coordinator-capsule", "--slug", "x", "--objective", "o", "--scope", "src/x.py"]
    assert orca_taskctl.main([*args, "--out", str(out)]) == 0

    rework = orca_taskctl.create_rework_capsule(
        out.read_text(encoding="utf-8"), "task_rework", tmp_path / "rework.yaml", "사유"
    )
    assert 'task_id: "task_rework"' in rework


def _report(**extra) -> dict:
    return {
        "schema": "ORCA_WORKER_DONE_V2",
        "version": "2.1.0",
        "task_id": "task_x",
        "status": "succeeded",
        "branch": "b",
        "commit": "abc",
        "commit_count": 1,
        "changed_files": ["src/app/services/x.py"],
        "read_files": [],
        "verification": [],
        "verdict": "candidate",
        "blocking_issues": [],
        **extra,
    }


def _summarize(tmp_path: Path, report: dict, capsule: Path) -> dict:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return summarize_worker_report(path, capsule_path=capsule)


def test_new_capsule_requires_fields_and_old_capsule_does_not(tmp_path):
    code, capsule = _expand(tmp_path, ACCEPTANCE + COUNTER)
    assert code == 0

    missing = _summarize(tmp_path, _report(), capsule)
    assert [f"필수 필드 누락: {name}" for name in NEW_FIELDS] == missing["violations"]

    old = tmp_path / "old.yaml"
    old.write_text(
        "".join(
            line
            for line in capsule.read_text(encoding="utf-8").splitlines(keepends=True)
            if not line.strip().startswith(NEW_FIELDS)
        ),
        encoding="utf-8",
    )
    assert _summarize(tmp_path, _report(), old)["violations"] == []


def test_digest_shows_only_non_empty_new_fields(tmp_path):
    code, capsule = _expand(tmp_path, ACCEPTANCE + COUNTER)
    assert code == 0
    report = _report(
        decisions_made=[], irreversible_changes=["색인 삭제, 재색인으로 복구"], missing_access=[]
    )
    summary = _summarize(tmp_path, report, capsule)
    assert summary["violations"] == []
    assert "색인 삭제, 재색인으로 복구" in summary["digest"]
    assert "Decisions made" not in summary["digest"]

    report["decisions_made"] = "문자열"
    violations = _summarize(tmp_path, report, capsule)["violations"]
    assert any("decisions_made" in v for v in violations)
