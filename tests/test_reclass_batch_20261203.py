"""비적격심사 코드 용역 공고 판정 배치 실행기 시험.

DB 와 네트워크를 쓰지 않습니다. 대상 행, 내려받기 함수, 추출 함수를 주입해
첨부 선택·재개·실패 처리·레코드 열·재판정 동작을 확인합니다.
"""

from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path

import pytest

QUALIFYING_TEXT = "조달청 일반용역 적격심사 세부기준에 따라 평가하여 낙찰자를 결정합니다."


def _unit(text: str, index: int = 1):
    from src.app.services.attachments.extract import TextUnit

    return TextUnit("para", index, text)


def _target(bid_no: str, order: str = "000", urls: list[str] | None = None):
    from scripts.reclass_batch import NoticeTarget

    urls = urls if urls is not None else ["https://www.g2b.go.kr/a.hwp"]
    raw: dict[str, object] = {
        "sucsfbidMthdCd": "낙030022",
        "stdNtceDocUrl": urls[0],
        "ntceSpecFileNm1": "입찰공고문.hwp",
    }
    for position, url in enumerate(urls[1:], start=2):
        raw[f"ntceSpecDocUrl{position}"] = url
        raw[f"ntceSpecFileNm{position}"] = f"첨부{position}.hwp"
    return NoticeTarget(
        bid_ntce_no=bid_no,
        bid_ntce_ord=order,
        category="Servc",
        source_method_code="낙030022",
        raw_data=raw,
    )


def _download_all(data: bytes = b"%PDF-1.4 fake"):
    calls: list[str] = []

    def _download(url: str) -> bytes | None:
        calls.append(url)
        return data

    return _download, calls


def _extract_qualifying(data: bytes, name: str):
    return [_unit(QUALIFYING_TEXT)]


def _run(tmp_path: Path, targets, **overrides):
    from scripts.reclass_batch import TextCache, run_batch

    params = {
        "out_path": tmp_path / "out.jsonl",
        "text_cache": TextCache(tmp_path / "texts"),
        "work_dir": tmp_path / "files",
        "download": _download_all()[0],
        "extractor": _extract_qualifying,
    }
    params.update(overrides)
    return run_batch(targets, **params)


def test_select_attachments_prefers_notice_and_task_documents():
    from scripts.reclass_batch import select_attachments

    raw = {
        "stdNtceDocUrl": "https://www.g2b.go.kr/0.hwp",
        "ntceSpecFileNm1": "입찰공고문.hwp",
    }
    names = {
        2: "과업지시서.hwp",
        3: "참고자료.hwp",
        4: "평가기준.hwp",
        5: "붙임3.hwp",
        6: "입찰안내서.hwp",
    }
    for i, name in names.items():
        raw[f"ntceSpecDocUrl{i}"] = f"https://www.g2b.go.kr/{i}.hwp"
        raw[f"ntceSpecFileNm{i}"] = name

    chosen = select_attachments(raw, max_files=4)

    assert 0 < len(chosen) <= 4
    assert chosen[0].name == "입찰공고문.hwp"
    assert "과업지시서.hwp" in [item.name for item in chosen]
    assert select_attachments(raw, max_files=0) == []
    assert len(select_attachments({"stdNtceDocUrl": "https://x"}, 4)) == 1


def test_rate_limiter_never_allows_interval_below_minimum():
    from scripts.reclass_batch import RateLimiter

    class FakeClock:
        def __init__(self) -> None:
            self.now = 0.0
            self.sleeps: list[float] = []

        def clock(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.sleeps.append(seconds)
            self.now += seconds

    clock = FakeClock()
    limiter = RateLimiter(1.05, clock=clock.clock, sleep=clock.sleep)
    stamps: list[float] = []
    for _ in range(5):
        limiter.wait()
        stamps.append(clock.now)

    gaps = [later - earlier for earlier, later in pairwise(stamps)]
    assert gaps
    assert all(gap >= 1.05 - 1e-9 for gap in gaps)


def test_fetcher_retry_path_keeps_request_interval():
    from scripts.reclass_batch import HttpAttachmentFetcher, RateLimiter

    class FakeClock:
        def __init__(self) -> None:
            self.now = 0.0
            self.requested: list[float] = []

        def clock(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    clock = FakeClock()
    limiter = RateLimiter(1.05, clock=clock.clock, sleep=clock.sleep)

    def _fetch(url: str, timeout: float) -> bytes:
        clock.requested.append(clock.now)
        if len(clock.requested) == 1:
            raise RuntimeError("temporary")
        return b"ok"

    fetcher = HttpAttachmentFetcher(limiter, fetch=_fetch, sleep=clock.sleep)
    assert fetcher.get("https://www.g2b.go.kr/a.hwp") == b"ok"
    assert len(clock.requested) == 2
    assert clock.requested[1] - clock.requested[0] >= 1.05 - 1e-9
    assert fetcher.get("https://example.com/a.hwp") is None


def test_resume_skips_done_notice_and_repairs_partial_line(tmp_path: Path):
    from src.app.services.method_reclass_rules import RULE_VERSION

    out_path = tmp_path / "out.jsonl"
    out_path.write_text(
        json.dumps(
            {
                "bid_ntce_no": "OLD-1",
                "bid_ntce_ord": "000",
                "rule_version": RULE_VERSION,
                "verdict": "undetermined",
            },
            ensure_ascii=False,
        )
        + "\n"
        + '{"bid_ntce_no": "BROKEN',
        encoding="utf-8",
    )
    download, calls = _download_all()

    stats = _run(
        tmp_path,
        [_target("OLD-1"), _target("NEW-1")],
        out_path=out_path,
        download=download,
    )

    assert stats.skipped == 1
    assert stats.processed == 1
    assert set(calls) == {"https://www.g2b.go.kr/a.hwp"}
    lines = out_path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    assert [record["bid_ntce_no"] for record in records] == ["OLD-1", "NEW-1"]


def test_extract_failure_is_recorded_as_undetermined(tmp_path: Path):
    from src.app.services.attachments.extract import AttachmentExtractionError

    def _broken(data: bytes, name: str):
        raise AttachmentExtractionError("지원하지 않는 형식")

    stats = _run(tmp_path, [_target("FAIL-1")], extractor=_broken)

    assert stats.processed == 1
    assert stats.failed == 1
    record = json.loads((tmp_path / "out.jsonl").read_text(encoding="utf-8"))
    assert record["verdict"] == "undetermined"
    assert record["extract_failed"] is True
    assert "지원하지 않는 형식" in record["error"]
    assert record["files_total"] == 1
    assert record["files_used"] == 0


def test_record_has_table_columns(tmp_path: Path):
    _run(tmp_path, [_target("COL-1")])
    record = json.loads((tmp_path / "out.jsonl").read_text(encoding="utf-8"))

    assert set(record) == {
        "bid_ntce_no",
        "bid_ntce_ord",
        "category",
        "source_method_code",
        "verdict",
        "standard_name",
        "standard_issuer",
        "standard_ref",
        "rule_key",
        "pass_score",
        "location",
        "quote",
        "quote_basis",
        "rule_id",
        "rule_version",
        "judged_at",
        "files_total",
        "files_used",
        "extract_failed",
        "error",
    }
    assert record["verdict"] == "qualification"
    assert record["extract_failed"] is False
    assert record["rule_version"]


def test_rejudge_uses_text_cache_without_download(tmp_path: Path):
    from scripts.reclass_batch import TextCache

    text_cache = TextCache(tmp_path / "texts")
    _run(tmp_path, [_target("REJ-1")], text_cache=text_cache)
    out_path = tmp_path / "rejudge.jsonl"

    def _must_not_download(url: str) -> bytes | None:
        raise AssertionError(f"재판정에서 내려받기를 호출했습니다: {url}")

    stats = _run(
        tmp_path,
        [_target("REJ-1")],
        out_path=out_path,
        text_cache=text_cache,
        download=_must_not_download,
        rejudge=True,
    )

    assert stats.processed == 1
    record = json.loads(out_path.read_text(encoding="utf-8"))
    assert record["verdict"] == "qualification"


def test_rejudge_without_cache_does_not_download(tmp_path: Path):
    from scripts.reclass_batch import TextCache

    def _must_not_download(url: str) -> bytes | None:
        raise AssertionError(f"재판정에서 내려받기를 호출했습니다: {url}")

    logs: list[str] = []
    stats = _run(
        tmp_path,
        [_target("MISS-1")],
        text_cache=TextCache(tmp_path / "texts"),
        download=_must_not_download,
        rejudge=True,
        progress_every=1,
        progress_log=logs.append,
    )

    assert stats.processed == 0
    assert stats.skipped_uncached == 1
    out_path = tmp_path / "out.jsonl"
    content = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    assert content.strip() == ""
    assert any("skipped_uncached=1" in line for line in logs)


def test_rejudge_emits_only_cached_notices(tmp_path: Path):
    from scripts.reclass_batch import TextCache

    text_cache = TextCache(tmp_path / "texts")
    _run(
        tmp_path,
        [_target("CACHE-1"), _target("CACHE-2")],
        text_cache=text_cache,
    )
    out_path = tmp_path / "rejudge.jsonl"

    logs: list[str] = []
    stats = _run(
        tmp_path,
        [_target("CACHE-1"), _target("MISS-1"), _target("CACHE-2")],
        out_path=out_path,
        text_cache=text_cache,
        download=lambda url: (_ for _ in ()).throw(AssertionError(url)),
        rejudge=True,
        progress_every=1,
        progress_log=logs.append,
    )

    records = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines()]
    assert [record["bid_ntce_no"] for record in records] == ["CACHE-1", "CACHE-2"]
    assert all(record["verdict"] == "qualification" for record in records)
    assert stats.processed == 2
    assert stats.skipped_uncached == 1
    assert any("skipped_uncached=1" in line for line in logs)


def test_main_summary_reports_skipped_uncached(tmp_path: Path, monkeypatch, capsys):
    from scripts import reclass_batch

    text_cache = reclass_batch.TextCache(tmp_path / "texts")
    text_cache.save_notice("CACHE-1", "000", [("입찰공고문.hwp#para1", QUALIFYING_TEXT)])
    out_path = tmp_path / "out.jsonl"

    class _FakeSession:
        def close(self) -> None:
            return None

    monkeypatch.setattr(reclass_batch, "count_targets", lambda session, code, since: 2)
    monkeypatch.setattr(
        reclass_batch,
        "iter_targets",
        lambda session, code, **kwargs: iter([_target("CACHE-1"), _target("MISS-1")]),
    )
    monkeypatch.setattr("src.app.core.db.SessionLocal", lambda: _FakeSession())

    code = reclass_batch.main(
        [
            "--codes",
            "낙030022",
            "--rejudge",
            "--out",
            str(out_path),
            "--text-cache",
            str(tmp_path / "texts"),
            "--work-dir",
            str(tmp_path / "files"),
        ]
    )

    records = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines()]
    assert code == 0
    assert [record["bid_ntce_no"] for record in records] == ["CACHE-1"]
    assert "skipped_uncached=1" in capsys.readouterr().err


def test_normal_batch_keeps_download_failure_record(tmp_path: Path):
    stats = _run(
        tmp_path,
        [_target("DOWN-1")],
        download=lambda url: None,
    )

    record = json.loads((tmp_path / "out.jsonl").read_text(encoding="utf-8"))
    assert stats.processed == 1
    assert stats.as_dict().get("skipped_uncached", 0) == 0
    assert record["verdict"] == "undetermined"
    assert record["extract_failed"] is True


def test_same_file_hash_is_not_extracted_twice(tmp_path: Path):
    calls: list[str] = []

    def _counting_extract(data: bytes, name: str):
        calls.append(name)
        return [_unit(QUALIFYING_TEXT)]

    targets = [
        _target("HASH-1", urls=["https://www.g2b.go.kr/same.hwp"]),
        _target("HASH-2", urls=["https://www.g2b.go.kr/same.hwp"]),
    ]
    stats = _run(tmp_path, targets, extractor=_counting_extract)

    assert stats.processed == 2
    assert calls == ["입찰공고문.hwp"]
    records = [
        json.loads(line)
        for line in (tmp_path / "out.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert all(record["extract_failed"] is False for record in records)


def test_dry_run_counts_targets_without_download(tmp_path: Path, monkeypatch):
    from scripts import reclass_batch

    class _FakeSession:
        def close(self) -> None:
            return None

    monkeypatch.setattr(
        reclass_batch,
        "count_targets",
        lambda session, code, since: 5,
    )
    monkeypatch.setattr(
        "src.app.core.db.SessionLocal",
        lambda: _FakeSession(),
    )

    assert reclass_batch.main(["--codes", "낙030022", "--dry-run"]) == 0


def test_prepare_output_drops_incomplete_tail(tmp_path: Path):
    from scripts.reclass_batch import prepare_output

    path = tmp_path / "out.jsonl"
    path.write_text(
        '{"bid_ntce_no": "A", "bid_ntce_ord": "000", "rule_version": "v1"}\n{"bid_ntce_no": "B"',
        encoding="utf-8",
    )
    done = prepare_output(path)
    assert done == {("A", "000", "v1")}
    assert path.read_text(encoding="utf-8").endswith("\n")


@pytest.mark.parametrize("max_files", [1, 2])
def test_max_files_limit_is_respected(tmp_path: Path, max_files: int):
    urls = [f"https://www.g2b.go.kr/{i}.hwp" for i in range(1, 5)]
    _run(tmp_path, [_target("CAP-1", urls=urls)], max_files=max_files)
    assert (tmp_path / "out.jsonl").exists()
