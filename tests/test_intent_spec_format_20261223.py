from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from scripts.orca_contract import parse_capsule_list, parse_capsule_scalar
from scripts.orca_taskctl import (
    create_rework_capsule,
    expand_intent_to_capsule,
    main,
    parse_intent,
)

SENDER_HANDLE = "term_intent_spec_20261223"

FULL_BUILDER_INTENT = """role: builder
industry_scope: "core4"
risk: high
objective: >
  빌더 지시서가 원인, 지켜야 할 동작, 합격 기준, 이유가 붙은 제약을
  구분해 전달하도록 등록 도구와 양식을 바꾼다.
why_now: >
  구현 방법을 지시하면 빌더가 대안을 검토하지 못하므로 지금 바꾼다.
scope:
  - "scripts/orca_taskctl.py"
  - "tests/test_intent_spec_format_20261223.py"
required_write_files:
  - "scripts/orca_taskctl.py"
  - "tests/test_intent_spec_format_20261223.py"
cause: >
  원인: 기존 등록 도구는 "원인"과 지켜야 할 동작을 구분하지 못하고
  구현 방법만 나열했다.
preserve_behavior:
  - "기존: 따옴표와 콜론이 있는 동작을 그대로 유지한다."
  - >
    여러 줄로 적은
    지켜야 할 동작
acceptance:
  - "새 시험이 기준 코드에서 실패한다: 이유는 재현이다."
  - >
    여러 줄 합격
    기준
constraints:
  - constraint: "기존 DB 스키마는 바꾸지 않는다."
    reason: "데이터 무손실 원칙(G1) 때문이다."
  - constraint: >
      허용 범위 밖 파일은 고치지 않는다.
    reason: >
      쓰기 범위 계약을 지키기 위해서다.
suggestions:
  - "파서를 작은 함수로 나누는 방법을 참고할 수 있다."
required_change:
  - "새 빌더 Intent 필수 칸이 빠지면 등록을 거부한다."
escalate_when:
  - "기존 API 응답 형식이 바뀌어야 하는 경우"
  - "외부 패키지: 새 의존성이 필요한 경우"
verification_commands:
  - "uv run pytest tests/test_intent_spec_format_20261223.py -q"
"""


def _write_intent(tmp_path: Path, text: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "intent.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _run_create(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    intent_text: str,
    *,
    extra_args: list[str] | None = None,
) -> tuple[int, list[list[str]]]:
    intent_path = _write_intent(tmp_path, intent_text)
    captured: list[list[str]] = []

    def fake_run_command(cmd: list[str], cwd: Path | None = None, timeout: int = 30):
        captured.append(list(cmd))
        return 0, json.dumps({"ok": True, "result": {"taskId": "task_created_20261223"}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", fake_run_command)
    monkeypatch.setattr("scripts.orca_taskctl.verify_skill_receipt", lambda: {"ok": True})
    monkeypatch.chdir(tmp_path)
    args = [
        "create",
        "--intent",
        str(intent_path),
        "--run-id",
        "run_20261223",
        "--capsule-dir",
        str(tmp_path / "capsules"),
        "--allow-core",
        "--from",
        SENDER_HANDLE,
    ]
    if extra_args:
        args.extend(extra_args)
    code = main(args)
    return code, captured


def test_full_builder_intent_expands_without_silent_drop() -> None:
    parsed = parse_intent(FULL_BUILDER_INTENT)

    assert "원인: 기존 등록 도구는" in parsed["cause"]
    assert "구분하지 못하고" in parsed["cause"]
    assert "구현 방법만 나열했다." in parsed["cause"]
    assert parsed["preserve_behavior"] == [
        "기존: 따옴표와 콜론이 있는 동작을 그대로 유지한다.",
        "여러 줄로 적은 지켜야 할 동작",
    ]
    assert parsed["acceptance"] == [
        "새 시험이 기준 코드에서 실패한다: 이유는 재현이다.",
        "여러 줄 합격 기준",
    ]
    assert parsed["constraints"] == [
        {
            "constraint": "기존 DB 스키마는 바꾸지 않는다.",
            "reason": "데이터 무손실 원칙(G1) 때문이다.",
        },
        {
            "constraint": "허용 범위 밖 파일은 고치지 않는다.",
            "reason": "쓰기 범위 계약을 지키기 위해서다.",
        },
    ]
    assert parsed["suggestions"] == ["파서를 작은 함수로 나누는 방법을 참고할 수 있다."]
    assert parsed["escalate_when"] == [
        "기존 API 응답 형식이 바뀌어야 하는 경우",
        "외부 패키지: 새 의존성이 필요한 경우",
    ]

    capsule = expand_intent_to_capsule(parsed, task_id="task_full", run_id="run_test")

    assert "cause:" in capsule
    assert "원인: 기존 등록 도구는" in capsule
    assert "구현 방법만 나열했다." in capsule
    assert "preserve_behavior:" in capsule
    assert "기존: 따옴표와 콜론이 있는 동작을 그대로 유지한다." in capsule
    assert "여러 줄로 적은 지켜야 할 동작" in capsule
    assert "constraints:" in capsule
    assert "기존 DB 스키마는 바꾸지 않는다." in capsule
    assert "데이터 무손실 원칙(G1) 때문이다." in capsule
    assert "허용 범위 밖 파일은 고치지 않는다." in capsule
    assert "쓰기 범위 계약을 지키기 위해서다." in capsule
    assert "suggestions:" in capsule
    assert "파서를 작은 함수로 나누는 방법을 참고할 수 있다." in capsule
    assert "따르지 않아도" in capsule
    assert parse_capsule_list(capsule, "required_change") == [
        "새 빌더 Intent 필수 칸이 빠지면 등록을 거부한다."
    ]
    escalate = parse_capsule_list(capsule, "escalate_when")
    assert "기존 API 응답 형식이 바뀌어야 하는 경우" in escalate
    assert "외부 패키지: 새 의존성이 필요한 경우" in escalate
    assert "allowed_write_files 범위를 벗어난 파일 수정이 필요한 경우" in escalate


def test_create_rejects_builder_intent_with_missing_or_placeholder_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, captured = _run_create(tmp_path, monkeypatch, FULL_BUILDER_INTENT)
    assert code == 0
    assert any("task-create" in cmd for cmd in captured)
    capsys.readouterr()

    cases = [
        (
            FULL_BUILDER_INTENT.replace(
                'cause: >\n  원인: 기존 등록 도구는 "원인"과 지켜야 할 동작을 구분하지 못하고\n'
                "  구현 방법만 나열했다.\n",
                "",
            ),
            "cause",
        ),
        (
            FULL_BUILDER_INTENT.replace(
                'cause: >\n  원인: 기존 등록 도구는 "원인"과 지켜야 할 동작을 구분하지 못하고\n'
                "  구현 방법만 나열했다.\n",
                'cause: "TODO"\n',
            ),
            "cause",
        ),
        (
            re.sub(
                r"preserve_behavior:\n(?:  - .*\n|    .*\n)+",
                "",
                FULL_BUILDER_INTENT,
            ),
            "preserve_behavior",
        ),
        (
            re.sub(
                r"preserve_behavior:\n(?:  - .*\n|    .*\n)+",
                'preserve_behavior:\n  - "작성 예정"\n',
                FULL_BUILDER_INTENT,
            ),
            "preserve_behavior",
        ),
        (
            re.sub(
                r"acceptance:\n(?:  - .*\n|    .*\n)+",
                'acceptance:\n  - "테스트 통과"\n',
                FULL_BUILDER_INTENT,
            ),
            "acceptance",
        ),
        (
            FULL_BUILDER_INTENT.replace(
                '  - constraint: "기존 DB 스키마는 바꾸지 않는다."\n'
                '    reason: "데이터 무손실 원칙(G1) 때문이다."\n',
                '  - constraint: "기존 DB 스키마는 바꾸지 않는다."\n    reason: ""\n',
            ),
            "constraints",
        ),
    ]
    for intent_text, expected_field in cases:
        case_dir = tmp_path / expected_field
        case_dir.mkdir(parents=True, exist_ok=True)
        code, captured = _run_create(case_dir, monkeypatch, intent_text)
        err = capsys.readouterr().err
        assert code == 2, (expected_field, err)
        assert expected_field in err, (expected_field, err)
        assert not any("task-create" in cmd for cmd in captured)


def test_common_builder_rules_injected_and_deduped() -> None:
    minimal = """role: builder
objective: >
  공통 규칙 자동 삽입을 확인한다.
cause: >
  작성자가 공통 규칙을 빠뜨릴 수 있다.
preserve_behavior:
  - "기존 시험이 계속 통과한다."
acceptance:
  - "새 시험이 통과한다."
constraints: []
scope:
  - "scripts/orca_taskctl.py"
"""
    capsule = expand_intent_to_capsule(parse_intent(minimal), task_id="task_a", run_id="run_a")
    anchors = [
        "작업 트리는 현재 디렉터리이며",
        "커밋 형식",
        "report_path 이름 그대로",
        "orca_worker_done_guard.py --send",
        "git merge --no-edit main",
        "달성 가능한지",
        "따르지 않아도",
    ]
    for anchor in anchors:
        assert capsule.count(anchor) == 1, anchor

    deduped = (
        minimal
        + """ground_truth:
  - "작업 트리는 현재 디렉터리이며 그 밖에 쓰면 계약 위반이다."
  - "커밋 형식은 feat:·test:·docs: 한국어 제목이고 Co-Authored-By 줄을 넣지 않는다."
  - "보고서는 report_path 이름 그대로 저장하고 branch 칸에는 git branch --show-current 값을 적으며 notes 는 600자 이내다."
  - "verification 은 scripts/orca_run_verification.py 로 채우고 완료 전송은 scripts/orca_worker_done_guard.py --send 로 한다."
  - "최종 검증 직전 git merge --no-edit main 한 번 수행한다."
  - "구현 전에 합격 기준이 제약 아래에서 달성 가능한지 확인하고 불가능하면 바로 질문한다."
  - "참고 제안은 따르지 않아도 되며 다르게 구현하면 보고서 notes 에 이유를 적는다."
"""
    )
    capsule2 = expand_intent_to_capsule(parse_intent(deduped), task_id="task_b", run_id="run_b")
    for anchor in anchors:
        assert capsule2.count(anchor) == 1, anchor


def test_docs_builder_intent_example_expands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = Path("docs/ops/orca_task_capsule_v2.md").read_text(encoding="utf-8")
    match = re.search(r"### [^\n]*새 빌더 Intent 예시[^\n]*\n.*?```yaml\n(.*?)```", doc, re.S)
    assert match is not None
    example = match.group(1)

    parsed = parse_intent(example)
    assert parsed["role"] == "builder"
    assert parsed["cause"]
    assert parsed["preserve_behavior"]
    assert parsed["acceptance"]
    assert parsed["constraints"]
    assert all(item.get("constraint") and item.get("reason") for item in parsed["constraints"])
    assert parsed["suggestions"]

    capsule = expand_intent_to_capsule(parsed, task_id="task_example", run_id="run_example")
    assert "cause:" in capsule
    assert "preserve_behavior:" in capsule
    assert "constraints:" in capsule
    assert "suggestions:" in capsule
    assert "따르지 않아도" in capsule

    code, captured = _run_create(tmp_path, monkeypatch, example)
    assert code == 0
    assert any("task-create" in cmd for cmd in captured)


def test_autopilot_builder_intent_uses_new_format_and_registers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.judge_autopilot import Autopilot

    autopilot = Autopilot.__new__(Autopilot)
    autopilot.repo_root = tmp_path
    selected = [{"normalized_phrase": "적격심사 세부기준", "verdict": "qualification", "count": 2}]
    text = Autopilot._builder_intent(autopilot, selected, tmp_path / "data" / "expect.json")

    parsed = parse_intent(text)
    assert parsed["role"] == "builder"
    assert parsed["cause"]
    assert parsed["preserve_behavior"]
    assert parsed["acceptance"]
    assert parsed["constraints"]
    assert all(item.get("constraint") and item.get("reason") for item in parsed["constraints"])
    assert "함수" not in str(parsed.get("required_change", ""))
    assert "RULE_VERSION" not in text

    code, captured = _run_create(tmp_path, monkeypatch, text)
    assert code == 0
    assert any("task-create" in cmd for cmd in captured)


def test_gold_vote_reviewer_and_rework_paths_still_register(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.judge_vote_dispatch import VoterConfig, build_worker_intent, render_intent_yaml

    voter = VoterConfig(
        name="claude-sonnet-4-6",
        model="claude-sonnet-4-6",
        agent="claude",
        family="anthropic",
    )
    investigator_text = render_intent_yaml(
        build_worker_intent(
            voter,
            request_rel="data/judge/batch/request.json",
            votes_rel="data/judge/batch/votes/claude-sonnet-4-6.json",
        )
    )
    investigator = parse_intent(investigator_text)
    assert investigator["role"] == "investigator"
    code, captured = _run_create(
        tmp_path / "investigator", monkeypatch, investigator_text, extra_args=["--skip-risk-tier"]
    )
    assert code == 0
    assert any("task-create" in cmd for cmd in captured)

    review_intent = """role: reviewer
task_id: task_review_20261223
target_task: task_builder_20261223
objective: 빌더 작업 검증
scope:
  - "docs/ops/orca_task_capsule_v2.md"
review_checklist:
  - id: "C1"
    question: "빠진 칸이 있는가?"
    defect_when: "yes"
    how: "시험 실행"
"""
    code, captured = _run_create(
        tmp_path / "reviewer",
        monkeypatch,
        review_intent,
        extra_args=["--skip-risk-tier", "--skip-skill-receipt"],
    )
    assert code == 0
    assert any("task-create" in cmd for cmd in captured)

    original_capsule = expand_intent_to_capsule(
        parse_intent(FULL_BUILDER_INTENT), task_id="task_old", run_id="run_old"
    )
    reworked = create_rework_capsule(
        original_capsule,
        "task_old_rework",
        tmp_path / "capsules" / "task_old_rework" / "capsule.yaml",
        "합격 기준 미충족",
        run_id="run_old",
    )
    assert "cause:" in reworked
    assert "preserve_behavior:" in reworked
    assert "constraints:" in reworked
    assert "suggestions:" in reworked
    assert parse_capsule_scalar(reworked, "task_id") == "task_old_rework"


BUILDER_ONLY_RULE_ANCHORS = (
    "커밋 형식은 feat:",
    "보고서는 report_path 이름 그대로 저장하고",
    "완료 전송은 scripts/orca_worker_done_guard.py --send",
    "최종 검증 직전 git merge --no-edit main",
)

SHARED_ROLE_RULE_ANCHORS = (
    "작업 트리는 현재 디렉터리이며 그 밖에 쓰면 계약 위반이다",
    "git stash, git add -A",
    "uv run python scripts/db_readonly_query.py",
)


def _expand_via_cli(tmp_path: Path, name: str, intent_text: str) -> str:
    intent_path = tmp_path / f"{name}_intent.yaml"
    intent_path.write_text(intent_text, encoding="utf-8")
    out_path = tmp_path / f"{name}_capsule.yaml"
    code = main(
        [
            "expand",
            "--intent",
            str(intent_path),
            "--out",
            str(out_path),
            "--task-id",
            f"task_{name}",
            "--run-id",
            "run_role_scope",
        ]
    )
    assert code == 0
    return out_path.read_text(encoding="utf-8")


def _reviewer_intent_text(extra_ground_truth: str = "") -> str:
    text = """role: reviewer
task_id: task_review_role
target_task: task_builder_role
objective: 역할별 공통 규칙 범위를 확인한다.
scope:
  - "docs/ops/orca_task_capsule_v2.md"
review_checklist:
  - id: "C1"
    question: "빠진 칸이 있는가?"
    defect_when: "yes"
    how: "시험 실행"
"""
    if extra_ground_truth:
        text += f"ground_truth:\n  - {extra_ground_truth}\n"
    return text


def test_role_scoped_common_rules_exclude_builder_only_and_keep_shared(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import VoterConfig, build_worker_intent, render_intent_yaml

    voter = VoterConfig(
        name="claude-sonnet-4-6",
        model="claude-sonnet-4-6",
        agent="claude",
        family="anthropic",
    )
    investigator_text = render_intent_yaml(
        build_worker_intent(
            voter,
            request_rel="data/judge/batch/request.json",
            votes_rel="data/judge/batch/votes/claude-sonnet-4-6.json",
        )
    )
    for name, text in (
        ("investigator", investigator_text),
        ("reviewer", _reviewer_intent_text()),
    ):
        capsule = _expand_via_cli(tmp_path, name, text)
        for anchor in BUILDER_ONLY_RULE_ANCHORS:
            assert anchor not in capsule, (name, anchor)
        for anchor in SHARED_ROLE_RULE_ANCHORS:
            assert capsule.count(anchor) == 1, (name, anchor)

    builder_capsule = _expand_via_cli(tmp_path, "builder", FULL_BUILDER_INTENT)
    for anchor in BUILDER_ONLY_RULE_ANCHORS + SHARED_ROLE_RULE_ANCHORS:
        assert builder_capsule.count(anchor) == 1, ("builder", anchor)


def test_builder_intent_forbidding_main_merge_does_not_receive_merge_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """자유 문장의 반대 표현은 예전처럼 규칙을 빼지 않는다. 규칙을 넣은 채 경고한다."""
    intent_text = (
        FULL_BUILDER_INTENT
        + """ground_truth:
  - "시험은 실제 main 병합을 하지 않는다."
"""
    )
    capsule = _expand_via_cli(tmp_path, "no_merge", intent_text)
    err = capsys.readouterr().err
    assert "시험은 실제 main 병합을 하지 않는다." in capsule
    assert "최종 검증 직전 git merge --no-edit main 한 번 수행한다" in capsule
    assert "경고" in err
    assert "main_merge" in err
    assert "exclude_common_rules" in err


def test_author_report_mention_fact_survives_all_roles_and_direct_expansion(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import VoterConfig, build_worker_intent, render_intent_yaml
    from scripts.orca_taskctl import strip_worker_report_declaration

    author_fact = (
        "보고서 경로 메모: report_path 는 .orca/reports/custom.json 이고 "
        "전송 도구는 scripts/orca_worker_done_guard.py --send 이다."
    )
    voter = VoterConfig(
        name="claude-sonnet-4-6",
        model="claude-sonnet-4-6",
        agent="claude",
        family="anthropic",
    )
    investigator = build_worker_intent(
        voter,
        request_rel="data/judge/batch/request.json",
        votes_rel="data/judge/batch/votes/claude-sonnet-4-6.json",
    )
    investigator["ground_truth"].append(author_fact)
    roles = (
        ("investigator", render_intent_yaml(investigator)),
        ("reviewer", _reviewer_intent_text(f'"{author_fact}"')),
        (
            "builder",
            FULL_BUILDER_INTENT + f'ground_truth:\n  - "{author_fact}"\n',
        ),
    )
    builder_capsule = ""
    for name, text in roles:
        capsule = _expand_via_cli(tmp_path, f"report_{name}", text)
        assert author_fact in capsule, name
        if name == "builder":
            builder_capsule = capsule

    stripped = strip_worker_report_declaration(builder_capsule)
    assert author_fact in stripped
    assert "보고서는 report_path 이름 그대로 저장하고" not in stripped


def test_anchor_phrase_mention_does_not_suppress_required_common_rule(tmp_path: Path) -> None:
    brushing_facts = [
        "작업 트리는 현재 디렉터리이며 검토 대상만 나열했다.",
        "git stash, git add -A 정도는 알아본다.",
        "너는 pi 워커다. 라는 문구를 봤다.",
        "uv run python scripts/db_readonly_query.py 파일을 읽었다.",
        "커밋 형식 논의가 아니라 문서만 고친다.",
        "참고로 scripts/orca_worker_done_guard.py --send 사용법을 조사했다.",
        "git merge --no-edit main 문구를 문서에서 보았다.",
        "합격 기준이 달성 가능한지 검토만 했다.",
        "제안은 따르지 않아도 된다고 메모했다.",
    ]
    ground_truth = "\n".join(f'  - "{fact}"' for fact in brushing_facts)
    intent_text = FULL_BUILDER_INTENT + f"ground_truth:\n{ground_truth}\n"
    capsule = _expand_via_cli(tmp_path, "brushing", intent_text)

    for fact in brushing_facts:
        assert fact in capsule
    assert "그 밖에 쓰면 계약 위반이다" in capsule
    assert "--no-verify" in capsule
    assert "명령은 앞에서 끝까지 기다린다" in capsule
    assert "형태로만 한다" in capsule
    assert "커밋 형식은 feat:" in capsule
    assert "보고서는 report_path 이름 그대로 저장하고" in capsule
    assert "최종 검증 직전 git merge --no-edit main 한 번 수행한다" in capsule
    assert "질문(orca orchestration ask)" in capsule
    assert "보고서 notes 에 이유를 적는다" in capsule


def test_real_dec_builder_sentences_keep_commit_report_and_merge_rules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    facts = [
        "비교 스크립트는 .cache/exp/ 에 두고 커밋하지 않는다.",
        "보고서와 챗봇이 각자 다시 계산하지 않는다.",
        "값은 보고서 어디에도 남기지 않는다.",
        "시험은 실제 main 병합을 하지 않는다.",
    ]
    ground_truth = "\n".join(f'  - "{fact}"' for fact in facts)
    intent_text = FULL_BUILDER_INTENT + f"ground_truth:\n{ground_truth}\n"
    capsule = _expand_via_cli(tmp_path, "dec_builder_facts", intent_text)
    err = capsys.readouterr().err

    for fact in facts:
        assert fact in capsule
    assert "커밋 형식은 feat:" in capsule
    assert "보고서는 report_path 이름 그대로 저장하고" in capsule
    assert "최종 검증 직전 git merge --no-edit main 한 번 수행한다" in capsule
    assert "경고" in err
    for rule_id in ("commit_format", "report_declaration", "main_merge"):
        assert rule_id in err, rule_id


def test_explicit_common_rule_exclusion_omits_only_that_rule_and_shows_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reason = "이 작업은 보고서를 만들지 않고 검증 결과만 남긴다."
    intent_text = (
        FULL_BUILDER_INTENT
        + f"""exclude_common_rules:
  - rule: report_declaration
    reason: "{reason}"
"""
    )
    code, captured = _run_create(tmp_path, monkeypatch, intent_text)
    out = capsys.readouterr()
    assert code == 0, out.err
    assert any("task-create" in cmd for cmd in captured)
    capsule_path = tmp_path / "capsules" / "task_created_20261223" / "capsule.yaml"
    capsule = capsule_path.read_text(encoding="utf-8")

    assert "보고서는 report_path 이름 그대로 저장하고" not in capsule
    assert "커밋 형식은 feat:" in capsule
    assert "최종 검증 직전 git merge --no-edit main 한 번 수행한다" in capsule
    assert "exclude_common_rules:" in capsule
    assert 'rule: "report_declaration"' in capsule
    assert reason in capsule
    assert "report_declaration" in out.out
    assert reason in out.out


def test_exclusion_without_reason_or_unknown_rule_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    no_reason = (
        FULL_BUILDER_INTENT
        + """exclude_common_rules:
  - rule: main_merge
"""
    )
    code, captured = _run_create(tmp_path / "no_reason", monkeypatch, no_reason)
    err = capsys.readouterr().err
    assert code == 2
    assert not any("task-create" in cmd for cmd in captured)
    assert "exclude_common_rules" in err
    assert "reason" in err
    assert "main_merge" in err

    blank_reason = (
        FULL_BUILDER_INTENT
        + """exclude_common_rules:
  - rule: main_merge
    reason: "   "
"""
    )
    code, captured = _run_create(tmp_path / "blank_reason", monkeypatch, blank_reason)
    err = capsys.readouterr().err
    assert code == 2
    assert not any("task-create" in cmd for cmd in captured)
    assert "exclude_common_rules" in err
    assert "reason" in err

    unknown_rule = (
        FULL_BUILDER_INTENT
        + """exclude_common_rules:
  - rule: no_such_rule
    reason: "없는 규칙을 빼려 했다."
"""
    )
    code, captured = _run_create(tmp_path / "unknown_rule", monkeypatch, unknown_rule)
    err = capsys.readouterr().err
    assert code == 2
    assert not any("task-create" in cmd for cmd in captured)
    assert "no_such_rule" in err


def test_expand_rejects_exclusion_without_reason(tmp_path: Path) -> None:
    intent_path = tmp_path / "bad_expand.yaml"
    intent_text = (
        FULL_BUILDER_INTENT
        + """exclude_common_rules:
  - rule: main_merge
    reason: ""
"""
    )
    intent_path.write_text(intent_text, encoding="utf-8")
    code = main(
        [
            "expand",
            "--intent",
            str(intent_path),
            "--out",
            str(tmp_path / "bad_expand_capsule.yaml"),
            "--task-id",
            "task_bad_expand",
            "--run-id",
            "run_role_scope",
        ]
    )
    assert code == 2


def test_render_intent_yaml_keeps_common_rule_exclusions_for_auto_engine() -> None:
    from scripts.judge_vote_dispatch import render_intent_yaml

    intent = {
        "role": "builder",
        "objective": "자동 엔진 경로에서 제외 칸이 보존되는지 확인한다.",
        "cause": "render_intent_yaml 이 중첩 제외 항목을 버릴 수 있다.",
        "preserve_behavior": ["기존 역할별 규칙 주입은 그대로다."],
        "acceptance": ["제외 칸이 해석과 확장을 지나 Capsule 에 보인다."],
        "constraints": [],
        "scope": ["docs/ops/orca_task_capsule_v2.md"],
        "exclude_common_rules": [
            {
                "rule": "main_merge",
                "reason": "시험 브랜치라 main 에 합치지 않는다.",
            }
        ],
    }
    rendered = render_intent_yaml(intent)
    parsed = parse_intent(rendered)
    assert parsed["exclude_common_rules"] == [
        {
            "rule": "main_merge",
            "reason": "시험 브랜치라 main 에 합치지 않는다.",
        }
    ]
    capsule = expand_intent_to_capsule(parsed, task_id="task_auto_path", run_id="run_auto")
    assert "최종 검증 직전 git merge --no-edit main 한 번 수행한다" not in capsule
    assert "exclude_common_rules:" in capsule
    assert "시험 브랜치라 main 에 합치지 않는다." in capsule
