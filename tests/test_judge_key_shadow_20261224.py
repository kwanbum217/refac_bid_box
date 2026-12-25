"""기준표 시험 모드(shadow)의 선택지 축소·투표 분류·일일 판정 보호를 확인합니다.

시험은 모두 DB·네트워크 없이 돕니다. 투표자는 가짜로 바꾸고, 공고 원문은 텍스트
저장소 조각 대신 짧은 문자열로 넣습니다.
"""

from __future__ import annotations

import importlib
import json
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

NOTICE_TITLE = "2026년 천안시 시설 청소용역"
SEGMENTS = (
    SimpleNamespace(
        text=(
            "천안시 시설 청소용역 적격심사 세부기준. 추정가격 5억원 미만 2억원 이상 구간은 "
            "충청남도 일반용역 적격심사 기준표를 적용하며 낙찰하한율은 87.995퍼센트로 한다. "
            "이행능력 심사 60점, 입찰가격 40점으로 배점한다."
        ),
        location="p.3",
        file_name="공고문.pdf",
    ),
    SimpleNamespace(
        text="입찰 참가자는 공고문을 반드시 확인하고 문의는 담당자에게 하여 주시기 바랍니다.",
        location="p.11",
        file_name="공고문.pdf",
    ),
)


def _notice(**overrides: Any):
    from src.app.services.judge.key_shadow import NoticeContext

    values: dict[str, Any] = {
        "bid_ntce_no": "R26BK00000001",
        "bid_ntce_ord": "000",
        "title": NOTICE_TITLE,
        "institution": "충청남도 천안시",
        "industry": "위생관리",
        "source_method_code": "낙030001",
        "announced": date(2026, 8, 1),
        "estimated_price": 300_000_000,
        "lower_rate": Decimal("87.995"),
        "method_name": "적격심사제-시설분야용역 적격심사",
    }
    values.update(overrides)
    return NoticeContext(**values)


def _option_index(options: Any, rule_key: str) -> int:
    for option in options:
        if option.rule_key == rule_key:
            return option.index
    raise AssertionError(f"{rule_key} 가 선택지에 없습니다: {[o.rule_key for o in options]}")


def _request(notice: Any):
    from src.app.services.judge.key_shadow import ShadowRequest, build_options, select_paragraphs

    options, _reasons = build_options(notice)
    return ShadowRequest(notice=notice, options=options, paragraphs=select_paragraphs(SEGMENTS))


class FakeVoter:
    """정해 둔 선택지를 그대로 돌려주는 투표자."""

    def __init__(
        self,
        name: str,
        *,
        option_index: int | None = None,
        evidence_index: int | None = 1,
        error: str | None = None,
        raises: Exception | None = None,
        confidence: float | None = -1.0,
    ) -> None:
        self.confidence = (0.97 if name == "jev" else None) if confidence == -1.0 else confidence
        self.name = name
        self.option_index = option_index
        self.evidence_index = evidence_index
        self.error = error
        self.raises = raises
        self.calls = 0

    def ask(self, request: Any):
        from src.app.services.judge.key_shadow import Vote

        self.calls += 1
        if self.raises is not None:
            raise self.raises
        option = request.option(self.option_index)
        return Vote(
            voter=self.name,
            option_index=self.option_index,
            rule_key=None if option is None else option.rule_key,
            evidence_index=self.evidence_index,
            error=self.error,
            confidence=self.confidence,
        )


def _agreeing_voters(request: Any):
    notice_rule = "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"
    index = _option_index(request.options, notice_rule)
    return [FakeVoter("jev", option_index=index), FakeVoter("ollama", option_index=index)]


# ---------------------------------------------------------------------------
# 선택지 축소
# ---------------------------------------------------------------------------


def test_options_carry_regional_rule_and_none_sentinel() -> None:
    from src.app.services.judge.key_shadow import NO_STANDARD, build_options

    options, reasons = build_options(_notice())

    keys = [option.rule_key for option in options]
    assert "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01" in keys
    assert keys[-1] == NO_STANDARD
    assert reasons == ()
    assert [option.index for option in options] == list(range(1, len(options) + 1))


def test_options_drop_other_region_and_uncomputable_keys() -> None:
    from src.app.services.judge.key_shadow import build_options

    options, _reasons = build_options(_notice())
    keys = {option.rule_key for option in options}

    # 다른 시·도 별표와, 조회 함수가 이 공고일에서 돌려주지 않는 키는 빠집니다.
    assert "SERVC_LOCAL_SEOUL_20240812_ATTACH_01" not in keys
    assert "SERVC_QUAL_HIST_2016_51_ATTACH_02" not in keys
    # 서로 다른 개정 판의 별표가 같은 목록에 나란히 놓이지 않습니다.
    prefixes = {key.rsplit("_ATTACH", 1)[0] for key in keys if "_ATTACH" in key}
    assert "SERVC_QUAL_PRE_20230501" not in prefixes


def test_unknown_region_keeps_region_reason() -> None:
    from src.app.services.judge.key_shadow import build_options

    options, reasons = build_options(_notice(institution="주식회사 어딘가", title="청소용역"))
    keys = {option.rule_key for option in options}
    assert "region_unknown" in reasons
    assert not any(key.startswith("SERVC_LOCAL_") for key in keys)


# ---------------------------------------------------------------------------
# 규칙 검사
# ---------------------------------------------------------------------------


def test_rule_check_flags_lwlt_mismatch() -> None:
    from src.app.services.judge.key_shadow import check_rule

    check = check_rule(
        "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01", _notice(lower_rate=Decimal("82.495"))
    )

    assert check.found is True
    assert check.passed is False
    assert "lwlt_mismatch" in check.reasons


def test_rule_check_rejects_key_from_other_edition() -> None:
    from src.app.services.judge.key_shadow import check_rule

    check = check_rule("SERVC_QUAL_HIST_2016_51_ATTACH_02", _notice())

    assert check.found is False
    assert check.reasons == ("not_computable",)


# ---------------------------------------------------------------------------
# 투표 분류
# ---------------------------------------------------------------------------


def _classify(voters: list[Any], notice: Any | None = None):
    from src.app.services.judge.key_shadow import classify_votes

    request = _request(notice or _notice())
    votes = [voter.ask(request) for voter in voters]
    return request, classify_votes(request=request, votes=votes, segments=SEGMENTS)


def test_two_agreeing_voters_with_verbatim_evidence_assign() -> None:
    request = _request(_notice())
    voters = _agreeing_voters(request)

    from src.app.services.judge.key_shadow import classify_votes

    votes = [voter.ask(request) for voter in voters]
    decision = classify_votes(request=request, votes=votes, segments=SEGMENTS)

    assert decision.assigned is True
    assert decision.rule_key == "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"
    assert decision.reasons == ()
    assert len(decision.evidence) == 2


def test_silent_voter_blocks_assignment() -> None:
    request = _request(_notice())
    voters = _agreeing_voters(request)
    voters[1] = FakeVoter("ollama", error="backend_unavailable")

    from src.app.services.judge.key_shadow import classify_votes

    votes = [voter.ask(request) for voter in voters]
    decision = classify_votes(request=request, votes=votes, segments=SEGMENTS)

    assert decision.classification == "needs_human"
    assert "voter_unavailable" in decision.reasons
    assert "voters_answered_lt_2" in decision.reasons
    assert decision.rule_key is None


def test_disagreement_blocks_assignment() -> None:
    request = _request(_notice())
    first = _agreeing_voters(request)[0]
    other_index = _option_index(request.options, "SERVC_QUAL_POST_20260526_ATTACH_01")

    from src.app.services.judge.key_shadow import classify_votes

    votes = [first.ask(request), FakeVoter("ollama", option_index=other_index).ask(request)]
    decision = classify_votes(request=request, votes=votes, segments=SEGMENTS)

    assert decision.classification == "needs_human"
    assert "voter_disagreement" in decision.reasons
    assert decision.rule_key is None


def test_answer_outside_options_is_dropped() -> None:
    from src.app.services.judge.key_shadow import Vote, vote_from_backend_text

    request = _request(_notice())
    vote = vote_from_backend_text(
        "ollama",
        json.dumps({"rule_key": len(request.options) + 5, "evidence": 1}),
        request,
    )

    assert vote.error == "option_out_of_range"
    assert vote.rule_key is None
    assert Vote(voter="ollama").answered is False


def test_evidence_not_in_source_blocks_assignment() -> None:
    request = _request(_notice())
    voters = _agreeing_voters(request)
    voters[0] = FakeVoter("jev", option_index=request.options[0].index, evidence_index=99)

    from src.app.services.judge.key_shadow import classify_votes

    votes = [voter.ask(request) for voter in voters]
    decision = classify_votes(request=request, votes=votes, segments=SEGMENTS)

    assert decision.classification == "needs_human"
    assert "evidence_missing" in decision.reasons


def test_evidence_paragraph_without_standard_wording_is_weak() -> None:
    from src.app.services.judge.key_shadow import (
        ShadowParagraph,
        classify_votes,
        select_paragraphs,
    )

    request = _request(_notice())
    index = _option_index(request.options, "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01")
    # 근거 후보 2번은 원문 조각에는 있지만 기준표 문구를 뒷받침하지 않습니다.
    request = type(request)(
        notice=request.notice,
        options=request.options,
        paragraphs=(
            select_paragraphs(SEGMENTS)[0],
            ShadowParagraph(index=2, text=SEGMENTS[1].text, location="p.11"),
        ),
    )
    voters = [FakeVoter("jev", option_index=index, evidence_index=2)]
    voters.append(FakeVoter("ollama", option_index=index, evidence_index=2))
    votes = [voter.ask(request) for voter in voters]
    decision = classify_votes(request=request, votes=votes, segments=SEGMENTS)

    assert decision.classification == "needs_human"
    assert "evidence_weak" in decision.reasons


def test_no_standard_answer_never_assigns() -> None:
    from src.app.services.judge.key_shadow import NO_STANDARD, classify_votes

    request = _request(_notice())
    none_index = _option_index(request.options, NO_STANDARD)
    voters = [
        FakeVoter("jev", option_index=none_index),
        FakeVoter("ollama", option_index=none_index),
    ]
    votes = [voter.ask(request) for voter in voters]
    decision = classify_votes(request=request, votes=votes, segments=SEGMENTS)

    assert decision.classification == "needs_human"
    assert "no_standard_selected" in decision.reasons


# ---------------------------------------------------------------------------
# 회차 실행: 캐시, 기록, 예외 격리
# ---------------------------------------------------------------------------


def _run(tmp_path: Path, *, voters: list[Any], segments: Any = SEGMENTS, **kwargs: Any):
    from src.app.services.judge.key_shadow import run_shadow

    notice = _notice()
    target = SimpleNamespace(
        bid_ntce_no=notice.bid_ntce_no,
        bid_ntce_ord=notice.bid_ntce_ord,
        bid_ntce_dt=datetime(2026, 8, 1),
        raw_data={
            "bidNtceNm": notice.title,
            "dminsttNm": notice.institution,
            "presmptPrce": str(notice.estimated_price),
            "sucsfbidLwltRate": str(notice.lower_rate),
            "sucsfbidMthdCd": "낙030001",
            "sucsfbidMthdNm": notice.method_name,
        },
    )
    return run_shadow(
        notices=[target],
        text_loader=lambda bid_no, order: segments,
        voters=voters,
        store_dir=tmp_path,
        **kwargs,
    )


def test_run_writes_records_and_asks_once(tmp_path: Path) -> None:
    request = _request(_notice())
    voters = _agreeing_voters(request)

    first = _run(tmp_path, voters=voters)

    assert first["processed"] == 1
    assert first["assigned"] == 1
    assert first["cache_hits"] == 0
    record_files = list(tmp_path.glob("records_*.jsonl"))
    assert len(record_files) == 1
    record = json.loads(record_files[0].read_text(encoding="utf-8").splitlines()[0])
    assert record["classification"] == "assigned"
    assert record["assigned_rule_key"] == "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"
    assert record["trial_mode"] is True
    assert record["votes"][0]["rule_key"] == record["assigned_rule_key"]

    second = _run(tmp_path, voters=voters)

    assert second["cache_hits"] == 1
    assert sum(voter.calls for voter in voters) == len(voters)


def test_needs_human_file_keeps_reason(tmp_path: Path) -> None:
    request = _request(_notice())
    voters = _agreeing_voters(request)
    voters[1] = FakeVoter("ollama", error="backend_unavailable")

    summary = _run(tmp_path, voters=voters)

    assert summary["needs_human"] == 1
    lines = (tmp_path / "needs_human.jsonl").read_text(encoding="utf-8").splitlines()
    item = json.loads(lines[0])
    assert item["notice_key"] == "R26BK00000001:000"
    assert "voter_unavailable" in item["reasons"]
    assert item["reason_text"]
    assert summary["new_needs_human"]


def test_missing_text_marks_needs_human_without_asking(tmp_path: Path) -> None:
    voter = FakeVoter("jev", option_index=1)

    summary = _run(tmp_path, voters=[voter], segments=())

    assert summary["processed"] == 1
    assert summary["needs_human"] == 1
    assert voter.calls == 0
    item = json.loads((tmp_path / "needs_human.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert item["reasons"] == ["text_missing"]


def test_failing_voter_and_loader_do_not_raise(tmp_path: Path) -> None:
    summary = _run(
        tmp_path,
        voters=[FakeVoter("jev", raises=RuntimeError("boom")), FakeVoter("ollama", option_index=1)],
        segments=SEGMENTS,
    )
    assert summary["status"] == "ok"
    assert summary["processed"] == 1

    def exploding(bid_no: str, order: str):
        raise RuntimeError("text store down")

    from src.app.services.judge.key_shadow import run_shadow

    target = SimpleNamespace(
        bid_ntce_no="R26BK00000002",
        bid_ntce_ord="000",
        bid_ntce_dt=None,
        raw_data={"dminsttNm": "충청남도"},
    )
    summary = run_shadow(
        notices=[target],
        text_loader=exploding,
        voters=[],
        store_dir=tmp_path,
    )
    assert summary["status"] == "ok"
    assert summary["errors"] == ["text_failed:RuntimeError"]


def test_records_never_contain_secret(tmp_path: Path, monkeypatch: Any) -> None:
    from src.app.core.config import settings

    secret = "ts-secret-value-12345"  # noqa: S105 (시험용 가짜 키)
    monkeypatch.setattr(settings, "TYPESAFE_API_KEY", secret)

    class LeakyVoter:
        name = "jev"

        def ask(self, request: Any):
            raise RuntimeError(f"unauthorized for key {secret}")

    _run(tmp_path, voters=[LeakyVoter(), FakeVoter("ollama", option_index=1)])

    written = "".join(path.read_text(encoding="utf-8") for path in tmp_path.rglob("*.json*"))
    assert secret not in written


# ---------------------------------------------------------------------------
# 운영 경로 보호
# ---------------------------------------------------------------------------


def test_shadow_module_never_writes_to_database() -> None:
    import inspect

    from src.app.services.judge import key_shadow

    source = inspect.getsource(key_shadow)
    forbidden = ("session.add(", "session.commit(", "session.delete(", ".add_all(", "INSERT INTO")
    for pattern in forbidden:
        assert pattern not in source, pattern
    assert "NoticeMethodReclassification" not in source


def test_voter_prompt_has_no_answer_field() -> None:
    from src.app.services.judge.key_shadow import JevKeyVoter, build_jev_body

    request = _request(_notice())
    body = build_jev_body(request)
    serialized = json.dumps(body, ensure_ascii=False)

    assert "gold" not in serialized.lower()
    assert "정답" not in serialized
    assert JevKeyVoter is not None


def test_daily_step_runs_by_default_and_can_be_turned_off(monkeypatch: Any) -> None:
    import asyncio

    # 사용자 결정(2026-12-24)대로 코드 기본은 켜짐입니다.
    from src.app.core.config import Settings, settings
    from src.tasks import judge_key_shadow
    from src.tasks.judge_daily_task import _run_key_shadow_step

    assert Settings.model_fields["JUDGE_KEY_SHADOW_ENABLED"].default is True
    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_ENABLED", True)

    async def fake_run(daily_result: dict[str, Any] | None = None, **_kwargs: Any):
        return {"status": "ok", "processed": 1}

    monkeypatch.setattr(judge_key_shadow, "run_after_daily", fake_run)
    result: dict[str, Any] = {"status": "success", "key_shadow_ready": True}
    asyncio.run(_run_key_shadow_step(result))
    assert result["key_shadow"] == {"status": "ok", "processed": 1}
    assert result["status"] == "success"

    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_ENABLED", False)
    off: dict[str, Any] = {"status": "success", "key_shadow_ready": True}
    asyncio.run(_run_key_shadow_step(off))
    assert off["key_shadow"] == {"status": "disabled"}


def test_daily_step_absorbs_shadow_failure(monkeypatch: Any) -> None:
    import asyncio

    from src.app.core.config import settings
    from src.tasks import judge_key_shadow
    from src.tasks.judge_daily_task import _run_key_shadow_step

    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_ENABLED", True)

    async def exploding(daily_result: dict[str, Any] | None = None, **_kwargs: Any):
        raise RuntimeError("shadow down")

    monkeypatch.setattr(judge_key_shadow, "run_after_daily", exploding)

    result: dict[str, Any] = {"status": "success", "judged": 3, "key_shadow_ready": True}
    asyncio.run(_run_key_shadow_step(result))

    assert result["status"] == "success"
    assert result["judged"] == 3
    assert result["key_shadow"]["status"] == "error"
    assert "shadow" not in json.dumps(result).lower().replace("key_shadow", "")


def test_daily_step_needs_a_finished_judge_and_coverage_run(monkeypatch: Any) -> None:
    import asyncio

    from src.app.core.config import settings
    from src.tasks import judge_key_shadow
    from src.tasks.judge_daily_task import _run_key_shadow_step

    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_ENABLED", True)
    calls: list[Any] = []

    async def fake_run(daily_result: dict[str, Any] | None = None, **_kwargs: Any):
        calls.append(daily_result)
        return {"status": "ok"}

    monkeypatch.setattr(judge_key_shadow, "run_after_daily", fake_run)
    # 운영 경로의 표식이 없는 결과(실행 실패, 시험의 가짜 판정 결과)로는 들어가지 않습니다.
    for result in (
        {"status": "error"},
        {"status": "success"},
        {"status": "success", "key_coverage": {"coverage_pct": 99.5}},
    ):
        asyncio.run(_run_key_shadow_step(result))
        assert result["key_shadow"] == {"status": "skipped", "reason": "daily_incomplete"}
    assert calls == []

    finished: dict[str, Any] = {"status": "success", "key_shadow_ready": True}
    asyncio.run(_run_key_shadow_step(finished))
    assert finished == {"status": "success", "key_shadow": {"status": "ok"}}
    assert len(calls) == 1


def test_operating_path_marks_the_run_after_judge_and_coverage(monkeypatch: Any) -> None:
    from src.tasks import judge_daily_task

    monkeypatch.setattr(
        judge_daily_task, "SessionLocal", lambda: SimpleNamespace(close=lambda: None)
    )
    monkeypatch.setattr(
        judge_daily_task, "_run_judge_daily", lambda _db, **_kwargs: {"status": "success"}
    )

    assert judge_daily_task._run_judge_daily_thread()["key_shadow_ready"] is True


def test_after_daily_marks_state_when_disabled(monkeypatch: Any) -> None:
    import asyncio

    from src.app.core.config import settings
    from src.tasks.judge_key_shadow import run_after_daily

    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_ENABLED", False)
    assert asyncio.run(run_after_daily({"status": "success"})) == {"status": "disabled"}


def test_shadow_switches_are_settings_fields(monkeypatch: Any) -> None:
    from src.app.core.config import Settings, settings

    assert "JUDGE_KEY_SHADOW_ENABLED" in Settings.model_fields
    from src.app.services.judge import key_shadow

    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_ENABLED", False)
    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_MAX_NOTICES", 7)
    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_VOTERS", "ollama, ollama")
    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_DIR", "data/other_shadow")

    assert key_shadow.enabled() is False
    assert key_shadow.max_notices_setting() == 7
    # 같은 AI 를 두 번 적어도 한 표입니다.
    assert [voter.name for voter in key_shadow.build_voters()] == ["ollama"]
    assert key_shadow.store_dir() == Path("data/other_shadow")


def test_prod_compose_keeps_shadow_off_and_key_on_worker_only() -> None:
    import yaml

    root = Path(__file__).resolve().parents[1]
    services = yaml.safe_load((root / "docker-compose.prod.yml").read_text(encoding="utf-8"))[
        "services"
    ]
    env = {
        name: dict(item.split("=", 1) for item in services[name]["environment"])
        for name in ("app", "worker")
    }
    for name in ("app", "worker"):
        assert env[name].get("JUDGE_KEY_SHADOW_ENABLED", "").endswith(":-false}")
    assert "TYPESAFE_API_KEY" in env["worker"]
    assert "TYPESAFE_API_KEY" not in env["app"]


def _three_targets() -> list[Any]:
    return [
        SimpleNamespace(
            bid_ntce_no=f"R26BK0000000{number}",
            bid_ntce_ord="000",
            bid_ntce_dt=datetime(2026, 8, 1),
            raw_data={
                "bidNtceNm": NOTICE_TITLE,
                "dminsttNm": "충청남도 천안시",
                "presmptPrce": "300000000",
                "sucsfbidLwltRate": "87.995",
            },
        )
        for number in (1, 2, 3)
    ]


def _run_many(tmp_path: Path, voters: list[Any], *, max_notices: int = 40) -> dict[str, Any]:
    from src.app.services.judge.key_shadow import run_shadow

    return run_shadow(
        notices=_three_targets(),
        text_loader=lambda _no, _ord: SEGMENTS,
        voters=voters,
        store_dir=tmp_path,
        max_notices=max_notices,
    )


def test_run_cost_is_summed_once_per_notice(tmp_path: Path) -> None:
    class PaidVoter(FakeVoter):
        cost_usd = 0.0

        def ask(self, request: Any):
            self.cost_usd += 0.001
            return super().ask(request)

    summary = _run_many(
        tmp_path, [PaidVoter("jev", option_index=1), FakeVoter("ollama", option_index=1)]
    )

    assert summary["processed"] == 3
    assert summary["cost_usd"] == 0.003


def test_silent_voter_is_asked_again_next_run(tmp_path: Path) -> None:
    silent = FakeVoter("jev", error="http_529")
    other = FakeVoter("ollama", option_index=1)

    _run_many(tmp_path, [silent, other])
    _run_many(tmp_path, [silent, other])

    assert silent.calls == 6
    # 같은 사유의 확인 필요 줄은 다시 쌓지 않습니다.
    lines = (tmp_path / "needs_human.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3


def test_cap_counts_only_new_questions(tmp_path: Path) -> None:
    voters = [FakeVoter("jev", option_index=1), FakeVoter("ollama", option_index=1)]

    first = _run_many(tmp_path, voters, max_notices=2)
    second = _run_many(tmp_path, voters, max_notices=2)

    assert first["processed"] == 2
    # 이미 물은 2건은 상한을 쓰지 않아 남은 1건이 처리됩니다.
    assert second["processed"] == 3
    assert voters[0].calls == 3


def test_eval_final_set_runs_only_once(tmp_path: Path, monkeypatch: Any) -> None:
    from scripts import judge_key_shadow_eval as tool

    def no_session() -> Any:
        raise AssertionError("두 번째 최종 측정은 DB 를 열기 전에 멈춰야 합니다.")

    monkeypatch.setattr(tool, "_session", no_session)
    (tmp_path / tool.LEDGER_NAME).write_text(
        json.dumps({"labels": ["A-tuning", "A-final"]}) + "\n", encoding="utf-8"
    )

    assert tool.main(["--set", "a", "--final", "--dir", str(tmp_path)]) == 2


def test_reason_codes_have_korean_text() -> None:
    from src.app.services.judge.key_shadow import REASON_TEXT

    assert REASON_TEXT
    for code, text in REASON_TEXT.items():
        assert re.fullmatch(r"[a-z0-9_]+", code), code
        assert text.endswith("."), code


# ---------------------------------------------------------------------------
# 정확도 측정 도구
# ---------------------------------------------------------------------------


def test_eval_set_b_matches_hand_verified_22() -> None:
    from scripts.judge_key_shadow_eval import (
        SET_B,
        SET_B_ANSWERABLE,
        SET_B_ESTIMATED,
        SET_B_NEEDS_HUMAN,
    )

    assert len(SET_B) == 22
    assert (SET_B_ANSWERABLE, SET_B_NEEDS_HUMAN, SET_B_ESTIMATED) == (11, 8, 3)
    labels = [entry["label"] for entry in SET_B]
    assert labels.count("estimated") == 3
    assert len({entry["bid_ntce_no"] for entry in SET_B}) == 22
    golds = [entry["gold"] for entry in SET_B if entry["label"] != "estimated"]
    assert golds.count("none") == 8
    assert "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01" in golds
    assert "SERVC_QUAL_PRE_20250901_ATTACH_01" in golds


def test_eval_estimated_entries_are_excluded_from_scoring() -> None:
    from scripts.judge_key_shadow_eval import summarize

    items = [
        {
            "notice_key": "A:000",
            "gold": "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01",
            "classification": "assigned",
            "chosen": "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01",
            "gold_in_options": True,
            "text_found": True,
        },
        {
            "notice_key": "B:000",
            "gold": "none",
            "classification": "needs_human",
            "chosen": None,
            "gold_in_options": True,
            "text_found": True,
            "reasons": ["voter_disagreement"],
        },
        {
            "notice_key": "C:000",
            "gold": None,
            "classification": "assigned",
            "chosen": "SERVC_QUAL_PRE_20250901_ATTACH_01",
            "gold_in_options": None,
            "text_found": True,
        },
    ]
    report = summarize(items, label="B")

    assert report["scored"] == 2
    assert report["estimated"] == 1
    assert report["accuracy"] == 0.5
    # 틀린 배정은 채점 대상에서만 셉니다. 추정 항목의 답은 따로 기록합니다.
    assert report["false_assign"] == 0
    assert len(report["estimated_answers"]) == 1
    assert report["estimated_answers"][0]["notice_key"] == "C:000"
    assert report["estimated_answers"][0]["chosen"] == "SERVC_QUAL_PRE_20250901_ATTACH_01"
    assert report["held"] == 1


def test_eval_stratified_sample_covers_rules_and_institutions() -> None:
    from scripts.judge_key_shadow_eval import SET_A_TOTAL, stratified_sample

    rows = []
    index = 0
    for key in (
        "SERVC_QUAL_POST_20260526_ATTACH_01",
        "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01",
    ):
        for name in ("서울특별시", "충청남도", "부산광역시"):
            for _ in range(40):
                rows.append(
                    {
                        "bid_ntce_no": f"R26BK{index:06d}",
                        "bid_ntce_ord": "000",
                        "rule_key": key,
                        "institution": name,
                    }
                )
                index += 1
    sample = stratified_sample(rows, total=SET_A_TOTAL)
    assert len(sample) == SET_A_TOTAL
    assert {row["rule_key"] for row in sample} == {
        "SERVC_QUAL_POST_20260526_ATTACH_01",
        "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01",
    }
    assert {"서울특별시", "충청남도", "부산광역시"} <= {row["institution"] for row in sample}
    assert len({row["bid_ntce_no"] for row in sample}) == len(sample)


def test_eval_option_building_ignores_gold() -> None:
    import inspect

    from scripts import judge_key_shadow_eval as evaluation

    source = inspect.getsource(evaluation.evaluate_notice)
    call = source[source.index("build_request(") : source.index("build_request(") + 60]
    assert "gold" not in call
    assert "gold_rule_key" not in call


# ---------------------------------------------------------------------------
# 2026-12-25 실측 지적
# ---------------------------------------------------------------------------


def _population_db(path: Path, *, filler: int) -> Any:
    """4개 업종 1건 뒤에 다른 업종의 빈 키 행이 `filler` 건 쌓인 SQLite 입니다."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    from src.app.services.method_reclass_rules import RULE_VERSION

    engine = create_engine(f"sqlite:///{path.as_posix()}")
    with engine.begin() as connection:
        for statement in (
            "CREATE TABLE notice_method_reclassifications (id INTEGER PRIMARY KEY, "
            "bid_ntce_no TEXT, bid_ntce_ord TEXT, rule_version TEXT, verdict TEXT, rule_key TEXT)",
            "CREATE TABLE bid_announcements (id INTEGER PRIMARY KEY, bid_ntce_no TEXT, "
            "bid_ntce_ord TEXT, bid_ntce_nm TEXT, bid_ntce_dt TEXT, ntce_kind_nm TEXT, "
            "category TEXT, raw_data TEXT)",
            "CREATE TABLE bid_announcement_license_limits (bid_ntce_no TEXT, "
            "lcns_lmt_nm TEXT, permsn_indstryty_list TEXT)",
        ):
            connection.execute(text(statement))
        raw = json.dumps({"sucsfbidMthdCd": "낙030001"}, ensure_ascii=False)
        for number in range(filler + 1):
            bid_no = f"R26BK{number:08d}"
            title = "시설 청소용역" if number == 0 else "도로 포장 설계"
            connection.execute(
                text(
                    "INSERT INTO notice_method_reclassifications "
                    "(bid_ntce_no, bid_ntce_ord, rule_version, verdict, rule_key) "
                    "VALUES (:no, '000', :version, 'qualification', '')"
                ),
                {"no": bid_no, "version": RULE_VERSION},
            )
            connection.execute(
                text(
                    "INSERT INTO bid_announcements (bid_ntce_no, bid_ntce_ord, bid_ntce_nm, "
                    "bid_ntce_dt, ntce_kind_nm, category, raw_data) VALUES "
                    "(:no, '000', :title, '2026-08-01 10:00:00', '등록공고', 'Servc', :raw)"
                ),
                {"no": bid_no, "title": title, "raw": raw},
            )
    return Session(engine)


def test_population_is_not_cut_before_industry_filter(tmp_path: Path) -> None:
    from src.app.services.judge.key_shadow import find_unkeyed_notices

    with _population_db(tmp_path / "population.db", filler=250) as session:
        targets = find_unkeyed_notices(session)

    assert [target.bid_ntce_no for target in targets] == ["R26BK00000000"]


def test_eval_population_query_runs_on_real_schema(tmp_path: Path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from scripts import judge_key_shadow_eval as tool
    from src.app.models.bids import BidAnnouncement
    from src.app.models.method_reclass import NoticeMethodReclassification

    engine = create_engine(f"sqlite:///{(tmp_path / 'schema.db').as_posix()}")
    BidAnnouncement.__table__.create(engine)
    NoticeMethodReclassification.__table__.create(engine)
    with Session(engine) as session:
        assert tool._population_rows(session) == []


def test_cited_standard_and_location_give_regions() -> None:
    from src.app.services.judge.key_shadow import build_region_directory, notice_regions

    directory = build_region_directory(
        [("재단법인 금산문화관광축제재단", "충청남도 금산군")],
        ["충청남도 아산시", "경기도 군포시", "서울특별시 중구", "부산광역시 중구"],
    )
    asan = _notice(institution="재단법인 아산시청소년재단", title="청소용역")
    geumsan = _notice(institution="재단법인 금산문화관광축제재단", title="안전관리 용역")
    quoted = _notice(institution="주식회사 어딘가", title="청소용역")

    assert notice_regions(asan, directory=directory) == ["충남"]
    assert notice_regions(geumsan, directory=directory) == ["충남"]
    assert notice_regions(quoted, "충청남도 일반용역 적격심사 세부기준에 따른다") == ["충남"]
    assert "중구" not in directory.by_sigungu


def test_national_agency_is_not_blocked_when_only_pps_is_cited() -> None:
    from src.app.services.judge.key_shadow import build_request

    notice = _notice(institution="국토관리청", title="청사 청소용역")
    pps = (
        SimpleNamespace(text="조달청 일반용역 적격심사 세부기준에 따라 심사합니다.", location="p1"),
    )
    plain = (
        SimpleNamespace(text="적격심사 대상이며 세부기준은 별도로 안내합니다.", location="p1"),
    )

    assert "region_unknown" not in build_request(notice, pps)[1]
    assert "region_unknown" in build_request(notice, plain)[1]


def test_pps_annex_needs_standard_name_or_annex() -> None:
    from src.app.services.judge.key_shadow import evidence_supports, resolve_shadow_rule

    rule = resolve_shadow_rule("SERVC_QUAL_POST_20260526_ATTACH_19", _notice(lower_rate=None))

    assert (
        evidence_supports(rule, "본 입찰은 적격심사 대상이며 문의는 담당자에게 하십시오.") is False
    )
    assert evidence_supports(rule, "조달청 일반용역 적격심사 세부기준을 적용합니다.") is True
    assert evidence_supports(rule, "적격심사는 별표 9 에 따릅니다.") is True
    assert evidence_supports(rule, "충청남도 일반용역 적격심사 세부기준 별표 9") is False


def test_long_segments_fit_the_local_context() -> None:
    from src.app.services.judge.key_shadow import _SYSTEM_PROMPT, _user_prompt, build_request

    long_text = "가" * 4_000 + " 충청남도 일반용역 적격심사 세부기준 " + "나" * 4_000
    segments = tuple(SimpleNamespace(text=long_text, location=f"p{n}") for n in range(30))
    request, _reasons = build_request(_notice(), segments)

    assert request.paragraphs
    assert "적격심사 세부기준" in request.paragraphs[0].text
    assert len(_SYSTEM_PROMPT) + len(_user_prompt(request)) <= 3_200


def test_context_overflow_is_recorded_apart() -> None:
    import httpx

    from src.app.services.judge.key_shadow import BackendKeyVoter, classify_votes

    class OverflowBackend:
        name = "ollama"
        model = "gemma4:e2b"

        def generate_structured(self, *_args: Any, **_kwargs: Any) -> str:
            response = httpx.Response(
                400,
                text="prompt is longer than the context length",
                request=httpx.Request("POST", "http://ollama/api/chat"),
            )
            response.raise_for_status()
            return ""

    request = _request(_notice())
    vote = BackendKeyVoter("ollama", backend=OverflowBackend()).ask(request)
    decision = classify_votes(request=request, votes=[vote], segments=SEGMENTS)

    assert vote.error == "context_overflow"
    assert "input_too_long" in decision.reasons
    assert "voter_unavailable" not in decision.reasons


def test_same_backend_never_counts_twice() -> None:
    from src.app.services.judge.key_shadow import BackendKeyVoter, classify_votes

    request = _request(_notice())
    index = _option_index(request.options, "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01")

    class Answering:
        name = "ollama"
        model = "gemma4:e2b"

        def generate(self, *_args: Any, **_kwargs: Any) -> str:
            return json.dumps({"rule_key": index, "evidence": 1})

    # 미지원 이름이나 폴백은 다른 백엔드가 답합니다. 그 표는 세지 않습니다.
    other = BackendKeyVoter("gpt", backend=Answering()).ask(request)
    assert other.error == "backend_mismatch"
    votes = [BackendKeyVoter("ollama", backend=Answering()).ask(request) for _ in range(2)]
    decision = classify_votes(request=request, votes=votes, segments=SEGMENTS)

    assert decision.classification == "needs_human"
    assert "voters_answered_lt_2" in decision.reasons


def test_pending_notice_is_bundled_on_the_next_day(tmp_path: Path, monkeypatch: Any) -> None:
    import asyncio

    from src.app.core.config import settings
    from src.tasks import judge_key_shadow

    sent: list[list[str]] = []

    async def fake_notify(_title: str, lines: list[str], **_kwargs: Any) -> None:
        sent.append(lines)

    monkeypatch.setattr(judge_key_shadow, "notify", fake_notify)
    monkeypatch.setattr(settings, "MLOPS_WEBHOOK_URL", "http://hook.invalid")
    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_DIR", str(tmp_path))
    needs = tmp_path / "needs_human.jsonl"

    def add(number: str) -> None:
        with needs.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"notice_key": number, "bid_ntce_no": number}) + "\n")

    state: dict[str, Any] = {}
    add("A")
    assert asyncio.run(judge_key_shadow._maybe_notify({}, state, "2026-12-25")) is True
    add("B")
    assert asyncio.run(judge_key_shadow._maybe_notify({}, state, "2026-12-25")) is False
    assert asyncio.run(judge_key_shadow._maybe_notify({}, state, "2026-12-26")) is True
    assert any(line.startswith("- B-") for line in sent[-1])
    assert not any(line.startswith("- A-") for line in sent[-1])


def test_daily_alert_and_state_survive_a_stuck_shadow_step(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import asyncio
    from contextlib import asynccontextmanager

    from src.app.core.config import settings
    from src.tasks import judge_daily_task, judge_key_shadow, worker

    events: list[str] = []

    @asynccontextmanager
    async def guard(_name: str):
        yield
        events.append("lock_released")

    async def fake_notify(*_args: Any, **_kwargs: Any) -> None:
        events.append("alert")

    async def stuck(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        events.append("shadow")
        await asyncio.sleep(30)
        return {}

    monkeypatch.setattr(worker, "heavy_task_guard", guard)
    monkeypatch.setattr(judge_daily_task, "notify", fake_notify)
    monkeypatch.setattr(judge_daily_task, "_judge_daily_enabled", lambda: True)
    monkeypatch.setattr(
        judge_daily_task,
        "_acquire_judge_daily_claim",
        lambda: SimpleNamespace(status="acquired", acquired=False, token=None),
    )
    monkeypatch.setattr(
        judge_daily_task,
        "_run_judge_daily_thread",
        lambda: {"status": "failed", "candidates": 1, "key_shadow_ready": True},
    )
    monkeypatch.setattr(judge_daily_task, "JUDGE_DAILY_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(judge_daily_task, "_alert_reason", lambda *_args: "failed")
    monkeypatch.setattr(judge_daily_task, "_alert_lines", lambda *_args: [])
    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_ENABLED", True)
    monkeypatch.setattr(settings, "JUDGE_KEY_SHADOW_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(judge_key_shadow, "run_after_daily", stuck)

    task = judge_daily_task.judge_daily_task
    inner = getattr(task, "__wrapped__", task)
    result = asyncio.run(getattr(inner, "__wrapped__", inner)({}))

    assert events == ["alert", "lock_released", "shadow"]
    assert (tmp_path / "state.json").exists()
    assert result["key_shadow"]["status"] == "error"


# ---------------------------------------------------------------------------
# 오배정 차단(2026-12-25 조정용 50건 지적)
# ---------------------------------------------------------------------------


def _busan(**overrides: Any):
    values: dict[str, Any] = {
        "institution": "부산광역시 북구",
        "title": "시설물 경비용역",
        "announced": date(2026, 1, 10),
        "estimated_price": 150_000_000,
        "lower_rate": Decimal("87.745"),
        "method_name": "적격심사제-관리규정외 수기심사(총점입력)",
    }
    values.update(overrides)
    return _notice(**values)


def _busan_segments(annex: str = "") -> tuple[Any, ...]:
    return (
        SimpleNamespace(
            text=f"「부산광역시 일반용역 적격심사 세부기준」(부산광역시 공고) {annex} 에 의거 평가합니다.",
            location="p.2",
            file_name="공고문.pdf",
        ),
    )


GB_GENERAL = "SERVC_LOCAL_GB_20260108_ATTACH_04"


def _gb() -> Any:
    return _busan(institution="경상북도 포항시", title="건물 청소용역", lower_rate=None)


def _gb_segments() -> tuple[Any, ...]:
    return (
        SimpleNamespace(
            text="다. 적격심사기준 : 경상북도 일반용역 적격심사 세부기준 [별표4] 를 적용합니다.",
            location="p.2",
            file_name="공고문.pdf",
        ),
    )


def _decide(notice: Any, rule_key: str, segments: Any, *, confidence: float | None = 0.97):
    from src.app.services.judge import key_shadow

    request, reasons = key_shadow.build_request(notice, segments)
    index = _option_index(request.options, rule_key)
    voters = [
        FakeVoter("jev", option_index=index, confidence=confidence),
        FakeVoter("ollama", option_index=index),
    ]
    return key_shadow.classify_votes(
        request=request,
        votes=[voter.ask(request) for voter in voters],
        segments=segments,
        extra_reasons=reasons,
    )


BUSAN_GENERAL = "SERVC_LOCAL_BUSAN_20250626_ATTACH_01"
BUSAN_SIMPLE = "SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR"


def test_general_and_simple_labor_without_mark_are_not_assigned() -> None:
    decision = _decide(_busan(), BUSAN_SIMPLE, _busan_segments())

    assert decision.assigned is False
    assert "service_type_ambiguous" in decision.reasons


def test_cited_annex_narrows_the_region_to_one_table() -> None:
    from src.app.services.judge.key_shadow import build_request

    request, _reasons = build_request(_gb(), _gb_segments())
    keys = {option.rule_key for option in request.options}

    assert GB_GENERAL in keys
    assert "SERVC_LOCAL_GB_20260108_ATTACH_01" not in keys
    assert _decide(_gb(), GB_GENERAL, _gb_segments()).assigned is True


def test_annex_shared_by_two_service_types_stays_ambiguous() -> None:
    decision = _decide(_busan(), BUSAN_GENERAL, _busan_segments("<별표1>"))

    assert "service_type_ambiguous" in decision.reasons


def test_method_name_narrows_to_simple_labor() -> None:
    from src.app.services.judge.key_shadow import build_request

    notice = _busan(method_name="적격심사제-단순노무용역 적격심사")
    keys = {o.rule_key for o in build_request(notice, _busan_segments())[0].options}

    assert BUSAN_SIMPLE in keys
    assert BUSAN_GENERAL not in keys


def test_low_or_missing_confidence_is_not_assigned() -> None:
    for confidence in (0.89, None):
        decision = _decide(_gb(), GB_GENERAL, _gb_segments(), confidence=confidence)
        assert decision.assigned is False, confidence
        assert "low_confidence" in decision.reasons


def test_edition_disagreement_with_engine_is_not_assigned() -> None:
    from src.app.services.judge.key_shadow import build_options

    options, _reasons = build_options(_notice(announced=date(2026, 1, 15), lower_rate=None))
    by_key = {option.rule_key: option for option in options}

    assert by_key["SERVC_LOCAL_CHUNGNAM_20211201_ATTACH_01"].blocked == "edition_conflict"


def test_institution_own_rules_are_offered_and_others_blocked() -> None:
    from src.app.services.judge.key_shadow import build_options

    notice = _notice(
        institution="한국지역난방공사",
        title="천안지사 시설분야 청소용역",
        announced=date(2026, 3, 1),
        lower_rate=None,
    )
    options, _reasons = build_options(notice)
    own = [o for o in options if o.rule_key.startswith("SERVC_INST_KDHC_20260101")]
    others = [o for o in options if o.rule_key.startswith("SERVC_QUAL_")]

    assert own
    assert others
    assert all(o.blocked == "institution_rule_exists" for o in others)


def test_institution_rule_not_yet_effective_blocks_everything() -> None:
    from src.app.services.judge.key_shadow import build_options

    _options, reasons = build_options(
        _notice(institution="재단법인 대구 애락원", announced=date(2026, 3, 1))
    )

    assert "institution_rule_unavailable" in reasons


def test_scoring_compares_resolved_rule_ids() -> None:
    evaluator = importlib.import_module("scripts.judge_key_shadow_eval")
    notice = _notice(estimated_price=3_000_000_000, announced=date(2026, 8, 1))
    gold = "SERVC_QUAL_POST_20260526_ATTACH_19"
    chosen = "SERVC_QUAL_POST_20260526_ATTACH_20"
    item = {
        "gold": gold,
        "chosen": chosen,
        "gold_rule_id": getattr(evaluator, "_rule_id", lambda key, _n: key)(gold, notice),
        "chosen_rule_id": getattr(evaluator, "_rule_id", lambda key, _n: key)(chosen, notice),
        "classification": "assigned",
    }

    report = evaluator.summarize([item], label="t")

    assert report["false_assign"] == 0
    assert report["correct"] == 1


def test_replay_reclassifies_without_asking(tmp_path: Path) -> None:
    from src.app.services.judge import key_shadow

    segments = _gb_segments()
    notice = _gb()
    request, _reasons = key_shadow.build_request(notice, segments)
    index = _option_index(request.options, GB_GENERAL)
    voters = [FakeVoter("jev", option_index=index), FakeVoter("ollama", option_index=index)]
    target = SimpleNamespace(
        bid_ntce_no=notice.bid_ntce_no,
        bid_ntce_ord=notice.bid_ntce_ord,
        bid_ntce_dt=datetime(2026, 1, 10),
        raw_data={
            "bidNtceNm": notice.title,
            "dminsttNm": notice.institution,
            "presmptPrce": "150000000",
            "sucsfbidMthdNm": notice.method_name,
        },
    )
    key_shadow.run_shadow(
        notices=[target],
        text_loader=lambda _no, _ord: segments,
        voters=voters,
        store_dir=tmp_path,
    )
    path = next(tmp_path.glob("records_*.jsonl"))
    record = json.loads(path.read_text("utf-8").splitlines()[0])
    evaluator = importlib.import_module("scripts.judge_key_shadow_eval")

    reports = evaluator.replay(path, text_loader=lambda _no, _ord: segments)

    assert record["paragraphs"][0]["index"] == 1
    assert reports[0]["items"][0]["classification"] == record["classification"] == "assigned"
    assert [voter.calls for voter in voters] == [1, 1]
