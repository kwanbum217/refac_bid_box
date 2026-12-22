"""모델 판단 없이 채운 투표표가 합의에 들어가지 않는지 확인합니다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

QUOTE = "납품 기한은 계약 체결 후 30일 이내"


def _batch(tmp_path: Path, codes: list[str]) -> tuple[Path, dict[str, Any]]:
    requests = [
        {
            "request_key": f"method_reclass:R{index:04d}",
            "allowed_codes": ["qualification", "not_qualification", "undetermined"],
            "candidates": [{"index": 1, "text": QUOTE}],
        }
        for index in range(len(codes))
    ]
    votes = [
        {
            "model": "pi-nemotron",
            "family": "nvidia",
            "request_key": request["request_key"],
            "code": code,
            "candidate_index": 1,
            "quote": QUOTE,
            "created_at": "2026-12-23T05:27:00+09:00",
        }
        for request, code in zip(requests, codes, strict=True)
    ]
    path = tmp_path / "votes_pi-nemotron.json"
    path.write_text(json.dumps(votes, ensure_ascii=False), encoding="utf-8")
    return path, {"requests": requests}


def _voter() -> Any:
    from scripts.judge_vote_dispatch import VoterConfig

    return VoterConfig(
        name="pi-nemotron",
        model="openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
        agent="pi",
        family="nvidia",
    )


@pytest.mark.parametrize("count", [20, 70])
def test_all_undetermined_votes_are_rejected(tmp_path: Path, count: int) -> None:
    from scripts.judge_vote_dispatch import _validate_vote_file

    path, request = _batch(tmp_path, ["undetermined"] * count)
    with pytest.raises(ValueError, match="모두 undetermined"):
        _validate_vote_file(path, _voter(), request)


@pytest.mark.parametrize(
    "codes",
    [
        ["undetermined"] * 19,
        ["undetermined"] * 69 + ["qualification"],
        ["qualification"] * 70,
    ],
)
def test_real_votes_are_still_accepted(tmp_path: Path, codes: list[str]) -> None:
    from scripts.judge_vote_dispatch import _validate_vote_file

    path, request = _batch(tmp_path, codes)
    _validate_vote_file(path, _voter(), request)


def test_worker_objective_requires_own_reading() -> None:
    from scripts.judge_vote_dispatch import build_worker_intent

    objective = build_worker_intent(_voter(), request_rel="r.json", votes_rel="v.json")["objective"]

    assert "직접 읽고" in objective
    assert "외부 모델 API 를 부르지 않는다" in objective
    assert "undetermined 로 채우지 않는다" in objective
    assert "escalation" in objective
