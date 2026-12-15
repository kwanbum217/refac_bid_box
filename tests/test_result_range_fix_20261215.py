"""
tests/test_result_range_fix_20261215.py

나라장터 조회 구간 상한 7일 대응과 실패 가시화 회귀 시험.

2026-11-18 이후 나라장터 OpenAPI 조회 구간 상한이 7일로 줄어 15일 구간 수집이
매일 resultCode 07(입력범위값 초과)로 실패했는데, 알림도 감시도 그 실패를 잡지
못했다. 이 시험은 (1) 구간이 7일을 넘지 않는지, (2) [07] 응답에 구간을 절반으로
나눠 재시도하고 하루 구간 실패는 실패로 남기는지, (3) 다른 오류 코드는 종전처럼
처리하는지, (4) 데이터 갱신 비성공이 알림과 실행 이력에 남는지, (5) 낙찰결과 적재
정체를 감시가 경고하고 실패로 기록하는지를 검증한다.

외부 API 는 부르지 않는다. HTTP 응답과 알림은 모두 모의 객체로 대체한다.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import src.app.services.api_collector as ac
import src.tasks.scheduled_tasks as scheduled_tasks
import src.tasks.worker as worker
from src.app.models.bids import BidResult
from src.app.services.api_collector import RangeCollectionError


def _xml_envelope(result_code: str, result_msg: str, *, items: int = 0) -> str:
    """나라장터 응답 봉투를 흉내 낸 XML 문자열을 만듭니다."""
    item_xml = "".join(
        f"<item><bidNtceNo>2026{i:06d}</bidNtceNo><bidNtceOrd>000</bidNtceOrd>"
        "<sucsfbidAmt>1000</sucsfbidAmt><sucsfbidRate>90.5</sucsfbidRate></item>"
        for i in range(items)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<response><header>"
        f"<resultCode>{result_code}</resultCode><resultMsg>{result_msg}</resultMsg>"
        "</header><body><items>"
        f"{item_xml}</items><totalCount>{items}</totalCount></body></response>"
    )


class _FakeResponse:
    """`_make_request_with_retry` 가 돌려주는 httpx.Response 대역입니다."""

    def __init__(self, text: str) -> None:
        self.text = text


def _install_fake_http(monkeypatch, handler):
    """HTTP 대신 handler(bgn, end) 가 XML 을 돌려주도록 바꾸고 요청 구간을 기록합니다."""
    requested: list[tuple[str, str]] = []

    async def fake_request(client, url, params, max_retries=5):
        bgn = str(params["inqryBgnDt"])[:8]
        end = str(params["inqryEndDt"])[:8]
        requested.append((bgn, end))
        return _FakeResponse(handler(bgn, end))

    monkeypatch.setattr(ac, "_make_request_with_retry", fake_request)
    return requested


def _day_span(start: str, end: str) -> int:
    return (datetime.strptime(end, "%Y%m%d") - datetime.strptime(start, "%Y%m%d")).days


def test_split_date_range_never_exceeds_seven_days():
    """수집 구간은 7일을 넘지 않고 첫 구간은 시작일부터 7일이다."""
    ranges = ac.split_date_range("20261101", "20261130")

    assert ac.RANGE_DAYS == 7
    assert len(ranges) >= 4, ranges
    assert ranges[0] == ("20261101", "20261107")
    assert ranges[-1][1] == "20261130"
    for start, end in ranges:
        assert _day_span(start, end) <= ac.RANGE_DAYS - 1, (start, end)


@pytest.mark.asyncio
async def test_range_exceeded_response_is_retried_with_halved_ranges(monkeypatch):
    """[07] 입력범위값 초과를 받으면 구간을 절반으로 나눠 하루 구간까지 재시도한다."""

    def handler(bgn: str, end: str) -> str:
        if _day_span(bgn, end) > 0:
            return _xml_envelope("07", "입력범위값 초과 에러")
        return _xml_envelope("00", "OK", items=1)

    requested = _install_fake_http(monkeypatch, handler)

    try:
        rows = await ac.fetch_bid_data("20261101", "20261107")
    except Exception as exc:  # 기준 코드는 [07] 에서 구간을 나누지 않고 실패한다
        pytest.fail(f"입력범위값 초과 응답에서 구간 분할 재시도가 일어나지 않았습니다: {exc}")

    assert len(rows) == 7, rows
    assert requested[0] == ("20261101", "20261107")
    assert ("20261101", "20261104") in requested
    assert ("20261105", "20261107") in requested
    # 분할을 반복해 하루 구간 7개를 모두 요청한다.
    single_day = {(start, end) for start, end in requested if _day_span(start, end) == 0}
    assert len(single_day) == 7, requested


@pytest.mark.asyncio
async def test_single_day_range_exceeded_is_left_as_failure(monkeypatch):
    """하루 구간도 [07] 이면 더 나누지 않고 그 구간을 실패로 남긴다."""

    def handler(bgn: str, end: str) -> str:
        return _xml_envelope("07", "입력범위값 초과 에러")

    requested = _install_fake_http(monkeypatch, handler)

    with pytest.raises(RangeCollectionError) as excinfo:
        await ac.fetch_bid_data("20261101", "20261102")

    assert excinfo.value.failed_ranges == [("20261101", "20261102")]
    # 두 날짜로 한 번 나눠 본 뒤 하루 구간에서 멈춘다(무한 재시도 없음).
    assert sorted(requested) == [
        ("20261101", "20261101"),
        ("20261101", "20261102"),
        ("20261102", "20261102"),
    ]


@pytest.mark.asyncio
async def test_other_result_codes_are_not_split(monkeypatch):
    """[07] 이 아닌 오류 코드는 구간을 나누지 않고 종전처럼 실패로 남긴다."""

    def handler(bgn: str, end: str) -> str:
        return _xml_envelope("30", "SERVICE KEY IS NOT REGISTERED ERROR")

    requested = _install_fake_http(monkeypatch, handler)

    with pytest.raises(RangeCollectionError) as excinfo:
        await ac.fetch_bid_data("20261101", "20261107")

    assert excinfo.value.failed_ranges == [("20261101", "20261107")]
    assert len(requested) == 1, requested


@pytest.mark.asyncio
async def test_record_schedule_keeps_failure_reason(monkeypatch):
    """예외 없이 실패한 결과도 schedule_run_log error_message 에 사유가 남는다."""
    captured: dict[str, object] = {}

    def fake_record_result(schedule_name, outcome, success):
        timing = worker.schedule_run_timing.get()
        captured["schedule_name"] = schedule_name
        captured["success"] = success
        captured["error_message"] = timing.error_message if timing is not None else None

    monkeypatch.setattr(worker, "record_schedule_result", fake_record_result)

    @scheduled_tasks._record_schedule("development_data_refresh")
    async def task(_ctx):
        return {
            "status": "partial_success",
            "error": "수집 부분 성공 (공고 120건, 낙찰 0건, 시도 13건 중 실패 4건)",
        }

    outcome = await task({})

    assert outcome["status"] == "partial_success"
    assert captured["success"] is False
    error_message = captured["error_message"]
    assert isinstance(error_message, str)
    assert "낙찰 0건" in error_message
    assert error_message.startswith("partial_success:")


@pytest.mark.asyncio
async def test_development_data_refresh_notifies_on_non_success(monkeypatch):
    """개발 데이터 최신화가 success 가 아니면 실패 알림을 보낸다."""
    monkeypatch.setattr(scheduled_tasks.settings, "AUTOMATION_DATA_REFRESH_SCHEDULE_ENABLED", True)
    monkeypatch.setattr(scheduled_tasks.settings, "AUTOMATION_NIGHTLY_SCHEDULE_ENABLED", False)
    monkeypatch.setattr(worker, "record_schedule_result", lambda *args, **kwargs: None)

    claim = scheduled_tasks.ScheduleClaimResult(
        status=scheduled_tasks.ScheduleClaimStatus.ACQUIRED,
        key="claim:dev",
        owner="test",
        ttl=60,
        token="token",
    )
    monkeypatch.setattr(scheduled_tasks, "acquire_schedule_claim", lambda *args, **kwargs: claim)
    monkeypatch.setattr(scheduled_tasks, "_create_scheduled_execution", lambda *args: "exec-1")

    async def fake_pipeline(ctx, **kwargs):
        return {
            "status": "failed",
            "run_mode": "refresh_data",
            "completed_steps": ["collect"],
            "error": "수집 부분 성공 (공고 120건, 낙찰 0건, 시도 13건 중 실패 4건)",
        }

    monkeypatch.setattr(scheduled_tasks, "run_automation_pipeline", fake_pipeline)
    sent: list[tuple[str, str, str]] = []

    async def fake_notify_task_failure(task_name, error, *, detail=""):
        sent.append((task_name, error, detail))

    monkeypatch.setattr(scheduled_tasks, "notify_task_failure", fake_notify_task_failure)

    outcome = await scheduled_tasks.development_data_refresh_task({})

    assert outcome["status"] == "failed"
    assert len(sent) == 1, sent
    task_name, error_text, detail = sent[0]
    assert task_name == "개발 데이터 최신화"
    assert "낙찰 0건" in error_text
    assert "exec-1" in detail


@pytest.mark.asyncio
async def test_coverage_monitor_warns_and_fails_when_results_are_stale(isolated_db, monkeypatch):
    """낙찰결과 적재가 기준일 넘게 멈추면 감시가 경고하고 status 를 ok 가 아니게 돌려준다."""
    from src.tasks import coverage_tasks

    now = datetime(2026, 12, 15, 3, 0, 0)
    isolated_db.add(
        BidResult(
            bid_ntce_no="2026120001",
            bid_ntce_ord="000",
            category="Servc",
            rl_openg_dt=now - timedelta(days=30),
            collected_at=now - timedelta(days=5),
        )
    )
    isolated_db.commit()

    sent: list[tuple[str, list[str], str]] = []

    async def fake_notify(title, lines, *, level="info"):
        sent.append((title, lines, level))

    monkeypatch.setattr(coverage_tasks, "SessionLocal", lambda: isolated_db)
    monkeypatch.setattr(coverage_tasks, "utcnow", lambda: now)
    monkeypatch.setattr(coverage_tasks, "notify", fake_notify)

    result = await coverage_tasks.result_coverage_monitor_task({})

    assert result["status"] != "ok", result["status"]
    assert result["result_collection"]["stale"] is True
    assert "낙찰결과 적재 정체" in result["error"]
    assert len(sent) == 1, sent
    title, lines, level = sent[0]
    assert title == "낙찰결과 적재 정체 경고"
    assert level == "warning"
    assert "5.0일" in "\n".join(lines)


@pytest.mark.asyncio
async def test_coverage_monitor_stays_quiet_when_results_are_fresh(isolated_db, monkeypatch):
    """낙찰결과 적재가 최근이면 경고하지 않고 status 는 ok 다."""
    from src.tasks import coverage_tasks

    now = datetime(2026, 12, 15, 3, 0, 0)
    isolated_db.add(
        BidResult(
            bid_ntce_no="2026120002",
            bid_ntce_ord="000",
            category="Servc",
            rl_openg_dt=now - timedelta(days=30),
            collected_at=now - timedelta(hours=6),
        )
    )
    isolated_db.commit()

    sent: list[tuple[str, list[str], str]] = []

    async def fake_notify(title, lines, *, level="info"):
        sent.append((title, lines, level))

    monkeypatch.setattr(coverage_tasks, "SessionLocal", lambda: isolated_db)
    monkeypatch.setattr(coverage_tasks, "utcnow", lambda: now)
    monkeypatch.setattr(coverage_tasks, "notify", fake_notify)

    result = await coverage_tasks.result_coverage_monitor_task({})

    assert result["status"] == "ok"
    assert result["result_collection"]["stale"] is False
    assert sent == []
