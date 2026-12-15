"""섀도 재수집이 실패 공고를 매 실행 다시 받지 않고, 요청 상한에서 스스로 멈추는지 확인한다.

2026-12-13 섀도 적재는 캐시 없는 공고 3,932건(첨부 약 1만 건)을 3시간 안에 끝내지
못해 두 번 강제 종료됐다. 표본 30건 실측에서 (1) 공고 한 건이 약 2.0초, 공유 간격
제한을 넣으면 약 3.2초가 걸려 전량이 3시간을 넘었고, (2) 첨부 79건 중 31건이 텍스트를
만들지 못해 그 공고는 캐시도 남기지 못했으며, (3) 실패 공고를 남기는 기록이 없어 다음
실행이 같은 다운로드를 다시 시도했다.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_judge_shadow_load_20261205 import (
    _factory,
    _method_row_count,
    _seed_notice,
)


def _run(shadow, factory, tmp_path: Path, download, **overrides):
    kwargs = {
        "domain": "method_reclass",
        "base_version": "method-old",
        "execute": True,
        "allow_refetch": True,
        "work_dir": tmp_path / "work",
        "text_cache_root": tmp_path / "texts",
        "session_factory": factory,
        "download": download,
    }
    kwargs.update(overrides)
    return shadow.run_shadow_load(**kwargs)


def test_failed_refetch_is_recorded_and_not_downloaded_again(isolated_db, tmp_path: Path) -> None:
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.services.method_reclass_rules import RULE_VERSION

    notice_no = "NOTICE-RF1"
    _seed_notice(isolated_db, notice_no, version="method-old")
    factory = _factory(isolated_db)
    downloads: list[str] = []

    def failing_download(url: str) -> bytes | None:
        downloads.append(url)
        return None

    summary, exit_code = _run(shadow, factory, tmp_path, failing_download)

    assert exit_code == 1
    assert summary["unresolved"][0]["reason"] == "refetch_failed"
    assert summary.get("refetch_failures") == 1
    assert _method_row_count(isolated_db, RULE_VERSION) == 0
    ledger = json.loads((tmp_path / "work" / "refetch_failures.json").read_text("utf-8"))
    assert ledger[f"{notice_no}_000"]["attempts"] == 1

    repeated, repeated_code = _run(shadow, factory, tmp_path, failing_download)

    assert repeated_code == 1
    assert repeated["unresolved"][0]["reason"] == "refetch_failed"
    assert len(downloads) == 2
    ledger_again = json.loads((tmp_path / "work" / "refetch_failures.json").read_text("utf-8"))
    assert ledger_again[f"{notice_no}_000"]["attempts"] == 2

    capped, capped_code = _run(shadow, factory, tmp_path, failing_download)

    assert capped_code == 1
    assert capped["unresolved"][0]["reason"] == "refetch_failed"
    assert capped.get("skipped_refetch_failed") == 1
    assert len(downloads) == 2
    assert _method_row_count(isolated_db, RULE_VERSION) == 0


def test_successful_retry_clears_failure_record(isolated_db, tmp_path: Path) -> None:
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.services.method_reclass_rules import RULE_VERSION, ReclassVerdict

    _seed_notice(isolated_db, "NOTICE-RF2", version="method-old")
    factory = _factory(isolated_db)
    downloads: list[str] = []

    def failing_download(url: str) -> bytes | None:
        downloads.append(url)
        return None

    _run(shadow, factory, tmp_path, failing_download)
    assert (tmp_path / "work" / "refetch_failures.json").is_file()

    def recovered_download(url: str) -> bytes:
        downloads.append(url)
        return b"fake-pdf"

    def fake_extractor(data: bytes, name: str):
        return [
            SimpleNamespace(
                index=1,
                text="가짜 첨부에는 적격심사 표현이 있습니다.",
                unit_type="page",
                table_index=None,
                cell_index=None,
            )
        ]

    def fake_judge(
        segments, *, notice_date=None, estimated_price=None, **registration
    ) -> ReclassVerdict:
        assert segments
        return ReclassVerdict(
            verdict="qualification",
            reason="fake_signal",
            rule_version=RULE_VERSION,
        )

    summary, exit_code = _run(
        shadow,
        factory,
        tmp_path,
        recovered_download,
        extractor=fake_extractor,
        judge=fake_judge,
    )

    assert exit_code == 0
    assert summary["coverage"] == 1.0
    assert summary.get("refetch_failures") == 0
    assert not (tmp_path / "work" / "refetch_failures.json").exists()
    assert _method_row_count(isolated_db, RULE_VERSION) == 1


def test_refetch_request_budget_stops_without_killing_the_run(
    isolated_db, tmp_path: Path, monkeypatch
) -> None:
    shadow = pytest.importorskip("scripts.judge_shadow_load")

    for notice_no in ("NOTICE-BG1", "NOTICE-BG2"):
        _seed_notice(isolated_db, notice_no, version="method-old")
    factory = _factory(isolated_db)
    downloads: list[str] = []
    monkeypatch.setattr(shadow, "REFETCH_REQUEST_BUDGET", 1, raising=False)

    def failing_download(url: str) -> bytes | None:
        downloads.append(url)
        return None

    summary, exit_code = _run(shadow, factory, tmp_path, failing_download)

    assert exit_code == 1
    assert len(downloads) == 1
    assert summary.get("refetch_budget_exhausted") is True
    reasons = {row["reason"] for row in summary["unresolved"]}
    assert "refetch_budget_exhausted" in reasons
    assert _method_row_count(isolated_db, "r15-20261205") == 0


def test_process_notice_reports_download_failure_reason(tmp_path: Path) -> None:
    from scripts.reclass_batch import NoticeTarget, TextCache, process_notice

    target = NoticeTarget(
        bid_ntce_no="NOTICE-RF3",
        bid_ntce_ord="000",
        category="Servc",
        source_method_code="낙030022",
        raw_data={
            "sucsfbidMthdCd": "낙030022",
            "ntceSpecDocUrl1": "https://example.com/notice.pdf",
            "ntceSpecFileNm1": "공고문.pdf",
        },
        bid_ntce_dt=None,
        other_orders=(),
    )

    record = process_notice(
        target,
        download=lambda url: None,
        extractor=lambda data, name: [
            SimpleNamespace(
                index=1,
                text="첨부 텍스트",
                unit_type="page",
                table_index=None,
                cell_index=None,
            )
        ],
        text_cache=TextCache(tmp_path / "texts"),
        work_dir=tmp_path / "files",
    )

    assert record is not None
    assert record["extract_failed"] is True
    assert "download_failed" in (record["error"] or "")
