"""상태 점검을 동시에 요청해도 정상 서버를 장애로 답하지 않는지 확인합니다."""

from __future__ import annotations

import asyncio
import threading
import time

from src.app.api.v1 import health


def test_concurrent_probes_share_one_running_check():
    release = threading.Event()
    calls: list[int] = []

    def check() -> None:
        calls.append(1)
        release.wait(1.5)

    async def probe_together():
        tasks = [
            asyncio.create_task(health._run_check("concurrent_probe", check)) for _ in range(6)
        ]
        await asyncio.sleep(0.05)
        release.set()
        return await asyncio.gather(*tasks)

    results = asyncio.run(probe_together())

    assert [result["ok"] for _, result in results] == [True] * 6
    assert len(calls) == 1


def test_concurrent_probes_all_see_real_failure():
    release = threading.Event()

    def check() -> None:
        release.wait(1.5)
        raise ConnectionError("down")

    async def probe_together():
        tasks = [asyncio.create_task(health._run_check("concurrent_fail", check)) for _ in range(3)]
        await asyncio.sleep(0.05)
        release.set()
        return await asyncio.gather(*tasks)

    results = asyncio.run(probe_together())

    assert all(not result["ok"] for _, result in results)
    assert all("ConnectionError" in result["detail"] for _, result in results)


def test_probe_that_gives_up_does_not_cancel_the_others(monkeypatch):
    release = threading.Event()

    def check() -> None:
        release.wait(1.5)

    async def scenario():
        impatient = health._start_daemon_check("give_up", check)
        patient = health._start_daemon_check("give_up", check)
        assert patient is not None, "막 시작된 확인은 함께 기다려야 합니다"
        impatient.cancel()
        await asyncio.sleep(0)
        release.set()
        return await asyncio.wait_for(patient, timeout=1)

    assert asyncio.run(scenario()) is None


def test_stuck_check_is_reported_without_waiting_again(monkeypatch):
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.5)
    release = threading.Event()

    def check() -> None:
        release.wait(5)

    async def scenario():
        _, first = await health._run_check("stuck", check)
        # Windows 시계는 약 16ms 단위라 제한 시간 직후에는 아직 지나지 않은 것으로 읽힐 수 있습니다.
        await asyncio.sleep(0.1)
        started = time.perf_counter()
        _, second = await health._run_check("stuck", check)
        return first, second, time.perf_counter() - started

    try:
        first, second, waited = asyncio.run(scenario())
    finally:
        release.set()

    assert not first["ok"]
    assert not second["ok"]
    assert waited < 0.4
