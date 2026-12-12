"""12-09 정기 실행 실패 회귀 시험.

투표자는 같은 sender 메일함을 공유한다. 앞 투표자의 question·escalation 이 뒤
투표자의 개입 요청으로 읽혀 정상 워커가 2분 만에 중단됐다.
"""

from __future__ import annotations

import json


def _check_stdout(messages: list[dict[str, object]]) -> str:
    return json.dumps({"ok": True, "result": {"messages": messages}}, ensure_ascii=False)


def test_other_dispatch_question_is_not_own_intervention() -> None:
    from scripts.judge_vote_dispatch import _dispatch_messages

    stdout = _check_stdout(
        [
            {
                "type": "question",
                "body": "x",
                "payload": {"taskId": "task_a", "dispatchId": "ctx_a"},
            },
            {"type": "escalation", "body": "y", "payload": {"dispatchId": "ctx_a"}},
        ]
    )
    assert _dispatch_messages(stdout, "ctx_b", "task_b") == []


def test_own_worker_done_is_selected_by_dispatch_or_task() -> None:
    from scripts.judge_vote_dispatch import _dispatch_messages

    stdout = _check_stdout(
        [
            {"type": "question", "payload": {"dispatchId": "ctx_a"}},
            {"type": "worker_done", "payload": json.dumps({"taskId": "task_b"})},
        ]
    )
    own = _dispatch_messages(stdout, "ctx_b", "task_b")
    assert own is not None
    assert [m["type"] for m in own] == ["worker_done"]


def test_message_without_ids_counts_as_own_and_non_json_returns_none() -> None:
    from scripts.judge_vote_dispatch import _dispatch_messages

    assert _dispatch_messages(_check_stdout([{"type": "worker_done"}]), "ctx_b", None) == [
        {"type": "worker_done"}
    ]
    assert _dispatch_messages("worker_done 도착", "ctx_b", "task_b") is None


def test_scratch_dir_for_voter_without_parent_dir() -> None:
    from scripts.judge_vote_dispatch import VoterConfig, build_worker_intent

    voter = VoterConfig(name="m", model="m", agent="a", family="f")
    intent = build_worker_intent(voter, request_rel="req.json", votes_rel="votes.json")
    assert intent["scope"] == ["votes.json", "work_m/"]
    assert "work_m/ 아래에만" in intent["objective"]
