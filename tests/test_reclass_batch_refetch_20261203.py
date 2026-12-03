"""재분류 배치 지정 공고 재수집 경로 시험.

DB 와 네트워크를 쓰지 않습니다. 공고 목록 파싱, 지정 공고 대상 구성, 다른
차수 첨부 병합, 텍스트 캐시 무시 재수집과 .bak 보존, sha 재추출 생략,
dry-run 집계를 주입한 함수로 확인합니다.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

QUALIFYING_TEXT = "조달청 일반용역 적격심사 세부기준에 따라 평가하여 낙찰자를 결정합니다."
OLD_TEXT = "예전 수집 본문"


def _unit(text: str, index: int = 1):
    from src.app.services.attachments.extract import TextUnit

    return TextUnit("para", index, text)


def _target(
    bid_no: str,
    order: str = "000",
    *,
    urls: list[str] | None = None,
    other_orders: tuple[tuple[str, dict[str, Any]], ...] = (),
):
    from scripts.reclass_batch import NoticeTarget

    urls = urls if urls is not None else ["https://www.g2b.go.kr/notice.hwp"]
    raw: dict[str, Any] = {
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
        other_orders=other_orders,
    )


def _raw(*, notice_name: str, url: str) -> dict[str, Any]:
    return {
        "sucsfbidMthdCd": "낙030022",
        "stdNtceDocUrl": url,
        "ntceSpecFileNm1": notice_name,
    }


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

    params: dict[str, Any] = {
        "out_path": tmp_path / "out.jsonl",
        "text_cache": TextCache(tmp_path / "texts"),
        "work_dir": tmp_path / "files",
        "download": _download_all()[0],
        "extractor": _extract_qualifying,
    }
    params.update(overrides)
    return run_batch(targets, **params)


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeSession:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def execute(self, statement: Any, params: Any = None) -> _FakeResult:
        return _FakeResult(self._rows)


def _db_row(bid_no: str, order: str, url: str, name: str) -> dict[str, Any]:
    return {
        "bid_ntce_no": bid_no,
        "bid_ntce_ord": order,
        "bid_ntce_dt": None,
        "category": "Servc",
        "raw_data": json.dumps(_raw(notice_name=name, url=url), ensure_ascii=False),
    }


def test_parse_notices_file_reads_json_and_line_lists(tmp_path: Path):
    from scripts.reclass_batch import parse_notices_file

    json_path = tmp_path / "notices.json"
    json_path.write_text(
        json.dumps(
            [
                {"bid_ntce_no": "R25BK00000001", "bid_ntce_ord": "000"},
                {"bid_ntce_no": "R25BK00000002", "bid_ntce_ord": "2"},
                {"bid_ntce_no": "R25BK00000001", "bid_ntce_ord": "000"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert parse_notices_file(json_path) == [
        ("R25BK00000001", "000"),
        ("R25BK00000002", "002"),
    ]

    line_path = tmp_path / "notices.txt"
    line_path.write_text(
        "# 지정 공고\nR25BK00000003_001\n\nR25BK00000004 3\n",
        encoding="utf-8",
    )
    assert parse_notices_file(line_path) == [
        ("R25BK00000003", "001"),
        ("R25BK00000004", "003"),
    ]


def test_build_notice_targets_only_listed_notices_and_other_orders():
    from scripts.reclass_batch import build_notice_targets

    rows = [
        _db_row("A", "000", "https://www.g2b.go.kr/a0", "공고문A0.hwp"),
        _db_row("A", "001", "https://www.g2b.go.kr/a1", "공고문A1.hwp"),
        _db_row("A", "002", "https://www.g2b.go.kr/a2", "공고문A2.hwp"),
        _db_row("B", "000", "https://www.g2b.go.kr/b0", "공고문B0.hwp"),
        _db_row("C", "000", "https://www.g2b.go.kr/c0", "공고문C0.hwp"),
    ]
    session = _FakeSession(rows)

    targets = build_notice_targets(
        session,
        [("A", "000"), ("C", "000")],
        include_other_orders=True,
    )

    assert [target.bid_ntce_no for target in targets] == ["A", "C"]
    assert [order for order, _ in targets[0].other_orders] == ["002", "001"]
    assert targets[1].other_orders == ()

    without_orders = build_notice_targets(session, [("A", "000")])
    assert without_orders[0].other_orders == ()


def test_other_order_attachments_merge_with_order_priority():
    from scripts.reclass_batch import select_notice_attachments

    own = _raw(notice_name="공고문_현재.hwp", url="https://www.g2b.go.kr/own")
    own["ntceSpecDocUrl2"] = "https://www.g2b.go.kr/own2"
    own["ntceSpecFileNm2"] = "내역서.hwp"
    other_orders = (
        ("002", _raw(notice_name="공고문_002.hwp", url="https://www.g2b.go.kr/o2")),
        ("001", _raw(notice_name="공고문_001.hwp", url="https://www.g2b.go.kr/o1")),
    )

    chosen = select_notice_attachments(own, "000", other_orders, max_files=4)

    assert [candidate.name for candidate in chosen] == [
        "공고문_현재.hwp",
        "공고문_002.hwp",
        "공고문_001.hwp",
        "내역서.hwp",
    ]
    assert select_notice_attachments(own, "000", other_orders, max_files=2) == chosen[:2]


def test_other_order_duplicate_url_is_used_once():
    from scripts.reclass_batch import select_notice_attachments

    own = _raw(notice_name="공고문_현재.hwp", url="https://www.g2b.go.kr/same")
    chosen = select_notice_attachments(
        own,
        "000",
        (("001", _raw(notice_name="공고문_001.hwp", url="https://www.g2b.go.kr/same")),),
        max_files=4,
    )

    assert [candidate.url for candidate in chosen] == ["https://www.g2b.go.kr/same"]


def test_refetch_ignores_cache_and_keeps_one_backup(tmp_path: Path):
    from scripts.reclass_batch import TextCache

    text_cache = TextCache(tmp_path / "texts")
    text_cache.save_notice("N1", "000", [("old.hwp#para 1", OLD_TEXT)])
    download, calls = _download_all()

    _run(
        tmp_path,
        [_target("N1")],
        text_cache=text_cache,
        download=download,
        refetch=True,
    )

    assert calls == ["https://www.g2b.go.kr/notice.hwp"]
    units = text_cache.load_notice("N1", "000")
    assert units is not None
    assert QUALIFYING_TEXT in "".join(content for _, content in units)
    backup_path = tmp_path / "texts" / "N1_000.json.gz.bak"
    backup_payload = json.loads(gzip.decompress(backup_path.read_bytes()))
    assert backup_payload["units"] == [["old.hwp#para 1", OLD_TEXT]]

    _run(
        tmp_path,
        [_target("N1")],
        out_path=tmp_path / "second.jsonl",
        text_cache=text_cache,
        download=_download_all(b"%PDF-1.4 other")[0],
        refetch=True,
    )
    assert (tmp_path / "texts" / "N1_000.json.gz.bak").read_bytes() == backup_path.read_bytes()


def test_refetch_leaves_unlisted_notice_cache_untouched(tmp_path: Path):
    from scripts.reclass_batch import TextCache

    text_cache = TextCache(tmp_path / "texts")
    text_cache.save_notice("A", "000", [("a.hwp#para 1", OLD_TEXT)])
    text_cache.save_notice("B", "000", [("b.hwp#para 1", OLD_TEXT)])
    b_path = tmp_path / "texts" / "B_000.json.gz"
    before = b_path.read_bytes()

    _run(
        tmp_path,
        [_target("A")],
        text_cache=text_cache,
        download=_download_all()[0],
        refetch=True,
    )

    assert b_path.read_bytes() == before
    assert not (tmp_path / "texts" / "B_000.json.gz.bak").exists()
    assert (tmp_path / "texts" / "A_000.json.gz.bak").exists()


def test_refetch_reuses_cached_hash_extraction(tmp_path: Path):
    from scripts.reclass_batch import TextCache

    calls: list[str] = []

    def _counting_extract(data: bytes, name: str):
        calls.append(name)
        return [_unit(QUALIFYING_TEXT)]

    text_cache = TextCache(tmp_path / "texts")
    _run(
        tmp_path,
        [_target("H1")],
        text_cache=text_cache,
        extractor=_counting_extract,
    )
    download, download_calls = _download_all()
    _run(
        tmp_path,
        [_target("H1")],
        out_path=tmp_path / "second.jsonl",
        text_cache=text_cache,
        download=download,
        extractor=_counting_extract,
        refetch=True,
    )

    assert calls == ["입찰공고문.hwp"]
    assert download_calls == ["https://www.g2b.go.kr/notice.hwp"]


def test_summarize_notice_plan_counts_only_missing_or_refetched(tmp_path: Path):
    from scripts.reclass_batch import TextCache, summarize_notice_plan

    text_cache = TextCache(tmp_path / "texts")
    text_cache.save_notice("A", "000", [("a.hwp#para 1", OLD_TEXT)])
    targets = [
        _target("A", urls=["https://www.g2b.go.kr/a1", "https://www.g2b.go.kr/a2"]),
        _target("B", urls=["https://www.g2b.go.kr/b1"]),
    ]

    cached_plan, cached_total = summarize_notice_plan(targets, text_cache=text_cache)
    assert cached_plan[0][1] == 0
    assert cached_plan[1][1] == 1
    assert cached_total == 1

    refetch_plan, refetch_total = summarize_notice_plan(
        targets,
        text_cache=text_cache,
        refetch=True,
    )
    assert [needed for _, needed in refetch_plan] == [2, 1]
    assert refetch_total == 3

    rejudge_plan, rejudge_total = summarize_notice_plan(
        targets,
        text_cache=text_cache,
        refetch=True,
        rejudge=True,
    )
    assert [needed for _, needed in rejudge_plan] == [0, 0]
    assert rejudge_total == 0


def test_rejudge_with_refetch_still_uses_text_cache(tmp_path: Path):
    from scripts.reclass_batch import TextCache

    text_cache = TextCache(tmp_path / "texts")
    text_cache.save_notice("R1", "000", [("old.hwp#para 1", QUALIFYING_TEXT)])

    def _must_not_download(url: str) -> bytes | None:
        raise AssertionError(f"재판정에서 내려받기를 호출했습니다: {url}")

    stats = _run(
        tmp_path,
        [_target("R1")],
        text_cache=text_cache,
        download=_must_not_download,
        rejudge=True,
        refetch=True,
    )

    assert stats.processed == 1
    assert not (tmp_path / "texts" / "R1_000.json.gz.bak").exists()


def test_default_batch_output_is_unchanged(tmp_path: Path):
    stats = _run(tmp_path, [_target("D1")])

    assert stats.processed == 1
    assert not list((tmp_path / "texts").glob("*.bak"))
    record = json.loads((tmp_path / "out.jsonl").read_text(encoding="utf-8"))
    assert record["bid_ntce_no"] == "D1"
    assert record["verdict"] == "qualification"
    assert record["files_total"] == 1
    assert record["files_used"] == 1
