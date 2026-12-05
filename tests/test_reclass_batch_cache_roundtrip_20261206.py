"""재분류 배치 텍스트 캐시의 쓰는 쪽과 읽는 쪽 형식이 같은지 확인합니다.

캐시를 쓰는 ``scripts/reclass_batch.py`` 의 ``TextCache`` 와 읽는
``scripts/judge_llm_review.py`` 가 ``[location, content]`` 두 필드 정의를
공유하는지, 그리고 정본과 다른 형태(길이 0·1·3 이상, 비문자열, None)가
``bad_format`` 으로 떨어지는지 실제 gzip 캐시 파일로 확인합니다.
운영 DB·네트워크·모델에는 닿지 않습니다.
"""

from __future__ import annotations

import gzip
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest


def _judge_review_module() -> Any:
    path = Path(__file__).parents[1] / "scripts/judge_llm_review.py"
    assert path.is_file(), "LLM 그림자 검토 실행기가 있어야 합니다"
    spec = importlib.util.spec_from_file_location("judge_llm_review_roundtrip", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write_raw_units(cache_dir: Path, bid_no: str, order: str, units: object) -> None:
    payload = json.dumps({"units": units}, ensure_ascii=False).encode("utf-8")
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{bid_no}_{order}.json.gz").write_bytes(gzip.compress(payload))


def test_writer_cache_is_read_as_ok_by_judge_llm_review(tmp_path: Path) -> None:
    """쓰는 쪽이 만든 캐시를 읽는 쪽이 ok 로 받는다."""
    from scripts.reclass_batch import TextCache

    judge = _judge_review_module()
    cache_dir = tmp_path / "texts"
    TextCache(cache_dir).save_notice(
        "R26BK00000001",
        "000",
        [
            ("공고문.pdf#쪽 1", "적격심사 기준에 따른다."),
            ("과업지시서.hwp#문단 2", "적격심사 통과점수는 80점이다."),
        ],
    )

    segments, state = judge._cached_segments(cache_dir, "R26BK00000001", "000")

    assert state == "ok"
    assert [(item.file_name, item.location, item.text) for item in segments] == [
        ("공고문.pdf", "쪽 1", "적격심사 기준에 따른다."),
        ("과업지시서.hwp", "문단 2", "적격심사 통과점수는 80점이다."),
    ]


def test_writer_and_reader_share_one_cache_unit_definition() -> None:
    """읽는 쪽 형식 검사는 쓰는 쪽의 정의를 그대로 쓴다."""
    from scripts import reclass_batch

    judge = _judge_review_module()
    canonical = getattr(reclass_batch, "cache_unit_pair", None)

    assert canonical is not None
    assert judge._cache_unit_pair is canonical
    assert canonical(["공고문.pdf#쪽 1", "적격심사 기준에 따른다."]) == (
        "공고문.pdf#쪽 1",
        "적격심사 기준에 따른다.",
    )
    assert canonical(["공고문.pdf#쪽 1", "적격심사 기준에 따른다.", "추가"]) is None


def test_writer_refuses_units_that_are_not_location_content_pairs(tmp_path: Path) -> None:
    """쓰는 쪽도 정본 형식이 아닌 쌍은 파일로 남기지 않는다."""
    from scripts.reclass_batch import TextCache

    cache = TextCache(tmp_path / "texts")

    for pairs in (
        [("공고문.pdf#쪽 1", "적격심사 기준에 따른다.", "추가")],
        [("공고문.pdf#쪽 1",)],
        [(1, "적격심사 기준에 따른다.")],
        [("공고문.pdf#쪽 1", None)],
        [("공고문.pdf#쪽 1", "   ")],
    ):
        with pytest.raises(ValueError):
            cache.save_notice("R26BK00000002", "000", pairs)  # type: ignore[arg-type]

    assert not (tmp_path / "texts" / "R26BK00000002_000.json.gz").exists()


@pytest.mark.parametrize(
    "units",
    [
        [],
        [[["공고문.pdf#쪽 1", "적격심사 기준에 따른다."]]],
        [["공고문.pdf#쪽 1", "적격심사 기준에 따른다.", "비정상 추가 필드"]],
        [["공고문.pdf#쪽 1"]],
        [["공고문.pdf#쪽 1", 80]],
        [["공고문.pdf#쪽 1", None]],
        [None],
    ],
)
def test_cache_units_outside_canonical_shape_are_bad_format(tmp_path: Path, units: object) -> None:
    """정본과 다른 캐시 unit 은 앞 필드만 쓰지 않고 bad_format 이 된다."""
    from scripts.reclass_batch import TextCache

    judge = _judge_review_module()
    cache_dir = tmp_path / "texts"
    _write_raw_units(cache_dir, "R26BK00000003", "000", units)

    segments, state = judge._cached_segments(cache_dir, "R26BK00000003", "000")

    assert state == "bad_format"
    assert segments == []
    assert TextCache(cache_dir).load_notice("R26BK00000003", "000") is None
