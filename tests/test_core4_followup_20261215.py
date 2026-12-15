"""NEWGAP2 가 남긴 후속 두 건을 확인합니다.

(1) 4개 업종 낱말 판별에서 하천 정비공사 이름("심청소하천", "강청소하천")의
    "청소" 부분 일치를 잡음으로 거르면서, 하천 쓰레기 청소처럼 실제 청소 업무는
    남기는지 확인합니다.
(2) ``scripts/text_store.py`` 가 캐시에 적힌 추출기 지문을 현재 지문과 대조해
    추출기가 바뀐 첨부를 재추출 대상으로 알려 주는지, 그 조회가 저장소 파일을
    쓰거나 지우지 않는지 확인합니다.

운영 DB 와 운영 저장소는 읽지 않습니다. 모든 경로는 임시 디렉터리이고, 새 심볼
import 는 시험 함수 안에서 합니다.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert, select


def _write_gz(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8")))


def _title_table(names: list[str]):
    engine = create_engine("sqlite://")
    metadata = MetaData()
    table = Table(
        "titles",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("bid_ntce_nm", String(200), nullable=False),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            insert(table),
            [{"id": index, "bid_ntce_nm": name} for index, name in enumerate(names, 1)],
        )
    return engine, table


def _kept_titles(names: list[str], label: str) -> set[str]:
    from src.rag.industry_terms import (
        INDUSTRY_TERM_KEYWORDS,
        title_keyword_condition,
    )

    engine, table = _title_table(names)
    condition = title_keyword_condition(
        table.c.bid_ntce_nm,
        {
            "industry_label": label,
            "title_keywords": list(INDUSTRY_TERM_KEYWORDS[label]),
        },
    )
    with engine.connect() as connection:
        return set(connection.execute(select(table.c.bid_ntce_nm).where(condition)).scalars())


def test_sohacheon_partial_match_is_not_cleaning_work() -> None:
    """하천 정비공사 이름의 "청소" 는 잡음이고, 실제 청소·미화 업무는 남습니다."""
    from src.rag.industry_terms import title_has_industry_work

    noise = [
        # R26BK01900096: "심청소하천" 의 "청소" 로 4개 업종에 잘못 들어온 건설폐기물 용역
        "심청소하천 정비사업 건설폐기물 처리 용역(총괄 및 1차분)",
        "이원 강청소하천정비공사 실시설계용역",
        "죽청소하천 정비사업 폐기물처리용역(총괄 및 1차분)",
    ]
    for title in noise:
        assert title_has_industry_work(title, "청소") is False, title

    work = [
        "2019년 하천, 소하천, 공유수면 청소 및 계도용역",
        "소하천 정화조 청소 용역",
        "청사 청소 용역",
    ]
    for title in work:
        assert title_has_industry_work(title, "청소") is True, title


def test_sohacheon_noise_rule_applies_to_title_condition() -> None:
    """SQL 조건도 같은 판정을 내야 합니다(낱말 규칙 단일 출처)."""
    names = [
        "심청소하천 정비사업 건설폐기물 처리 용역(총괄 및 1차분)",
        "2020년 하천,소하천,공유수면 단속 및 청소 용역",
        "청사 청소 용역",
    ]

    kept = _kept_titles(names, "청소")

    assert kept == {
        "2020년 하천,소하천,공유수면 단속 및 청소 용역",
        "청사 청소 용역",
    }


def test_stale_extractor_entries_compare_recorded_fingerprint(tmp_path: Path) -> None:
    """지문이 다른 캐시와 지문이 없는 옛 캐시를 재추출 대상으로 골라냅니다."""
    from scripts.text_store import (
        STALE_REASON_DIFFERENT,
        STALE_REASON_MISSING,
        TextStore,
        hash_path,
        notice_path,
        stale_extractor_entries,
    )

    root = tmp_path / "store"
    store = TextStore(root, source="extract", extractor_version="ex-new")
    store.save_notice("R26BK00000001", "000", [("공고문.pdf#쪽 1", "새 추출 본문")])
    old_hash = "a" * 64
    store.save_hash(old_hash, [("paragraph", 0, "새 추출 해시", None, None)])

    # 추출기가 바뀌기 전에 뽑은 파일과 지문이 없는 옛 캐시를 같은 저장소에 둡니다.
    stale_notice = notice_path(root, "R26BK00000002", "000")
    _write_gz(
        stale_notice,
        {
            "units": [["공고문.pdf#쪽 1", "옛 추출 본문"]],
            "source": "extract",
            "extractor_version": "ex-old",
        },
    )
    stale_hash = hash_path(root, "b" * 64)
    _write_gz(stale_hash, {"units": [["paragraph", 0, "옛 해시", None, None]]})
    up_to_date_hash = hash_path(root, old_hash)
    _write_gz(
        up_to_date_hash,
        {
            "units": [["paragraph", 0, "새 추출 해시", None, None]],
            "extractor_version": "ex-new",
        },
    )

    entries = {entry.key: entry for entry in stale_extractor_entries(root, version="ex-new")}

    assert set(entries) == {"R26BK00000002_000", "b" * 64}
    assert entries["R26BK00000002_000"].kind == "notice"
    assert entries["R26BK00000002_000"].reason == STALE_REASON_DIFFERENT
    assert entries["R26BK00000002_000"].recorded_version == "ex-old"
    assert entries["b" * 64].kind == "hash"
    assert entries["b" * 64].reason == STALE_REASON_MISSING
    assert entries["b" * 64].recorded_version is None
    assert entries["R26BK00000002_000"].path == stale_notice

    # 저장소가 남기는 지문을 기본값으로 씁니다.
    assert {entry.key for entry in store.stale_extractor_entries()} == set(entries)
    assert {entry.key for entry in store.stale_extractor_entries(kind="notice")} == {
        "R26BK00000002_000"
    }


def test_stale_extractor_lookup_writes_nothing(tmp_path: Path) -> None:
    """재추출 대상 조회는 읽기 전용입니다(파일 내용·목록·크기 그대로)."""
    from scripts.text_store import TextStore, hash_path, notice_path, stale_extractor_entries

    root = tmp_path / "store"
    TextStore(root, source="extract", extractor_version="ex-old").save_notice(
        "R26BK00000003", "000", [("공고문.pdf#쪽 1", "옛 본문")]
    )
    TextStore(root, source="extract", extractor_version="ex-old").save_hash(
        "c" * 64, [("paragraph", 0, "옛 해시", None, None)]
    )

    def snapshot() -> dict[Path, tuple[int, bytes]]:
        return {
            path: (path.stat().st_mtime_ns, path.read_bytes())
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    before = snapshot()
    entries = stale_extractor_entries(root, version="ex-new")
    after = snapshot()

    assert {entry.path for entry in entries} == {
        notice_path(root, "R26BK00000003", "000"),
        hash_path(root, "c" * 64),
    }
    assert before == after


def test_stale_extractor_option_lists_entries(tmp_path: Path, capsys: Any) -> None:
    """명령줄 옵션이 재추출 대상 목록을 JSON 으로 냅니다."""
    from scripts.text_store import TextStore, main

    root = tmp_path / "store"
    TextStore(root, source="extract", extractor_version="ex-old").save_notice(
        "R26BK00000004", "000", [("공고문.pdf#쪽 1", "옛 본문")]
    )

    code = main(
        [
            "--root",
            str(root),
            "--stale-extractor-version",
            "--extractor-version",
            "ex-new",
            "--json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [item["key"] for item in payload] == ["R26BK00000004_000"]
    assert payload[0]["reason"] == "different"
    assert payload[0]["recorded_version"] == "ex-old"
