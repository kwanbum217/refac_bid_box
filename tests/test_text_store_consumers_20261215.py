"""옛 공고 텍스트 캐시를 직접 읽던 소비자 두 곳의 공유 저장소 전환 시험 (2026-12-15).

``scripts/judge_llm_review.py`` 와 ``scripts/copilot_payment_deduction_survey.py`` 가
기본값을 주 저장소 공유 텍스트 저장소(``data/text_store``)로 풀고, ``notices/``
새 배치와 옛 평면 배치(``<저장소 루트>/<공고번호>_<차수>.json.gz``)를 모두 읽는지
고정한다. 옛 캐시 세 곳(``.cache/reclass_batch/texts``, ``.cache/k2/texts``,
``.cache/manual_eval/texts``)을 지워도 두 스크립트가 읽는 텍스트가 바뀌지 않아야
한다.
"""

from __future__ import annotations

import csv
import gzip
import json
import sys
from pathlib import Path
from typing import Any

BID_NO = "R26BK00000888"
ORDER = "000"
PAYMENT_DEDUCTION_TEXT = "귀책사유로 용역대가를 삭감하며 이의를 제기할 수 없다."
SAMPLE_FIELDS = [
    "document",
    "unit_index",
    "quote",
    "level_before",
    "unit_text",
    "verdict",
    "note",
]


def _judge_module() -> Any:
    import scripts.judge_llm_review as judge

    return judge


def _survey_module() -> Any:
    import scripts.copilot_payment_deduction_survey as survey

    return survey


def _write_notice(root: Path, texts: list[str], *, legacy: bool) -> Path:
    """공고 텍스트 캐시 한 건을 새 배치 또는 옛 평면 배치로 쓴다."""
    units = [[f"공고문.pdf#쪽 {index + 1}", text] for index, text in enumerate(texts)]
    payload = gzip.compress(json.dumps({"units": units}, ensure_ascii=False).encode("utf-8"))
    name = f"{BID_NO}_{ORDER}.json.gz"
    path = root / name if legacy else root / "notices" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def test_judge_default_text_cache_is_shared_store(monkeypatch: Any) -> None:
    """``--text-cache`` 를 주지 않으면 주 저장소 공유 저장소를 읽는다."""
    from scripts.text_store import default_text_store_root, resolve_text_store_root

    judge = _judge_module()
    monkeypatch.delenv("TEXT_STORE_ROOT", raising=False)
    monkeypatch.setattr(sys, "argv", ["judge_llm_review.py", "--domain", "method_reclass"])

    args = judge._parse_args()

    assert judge.DEFAULT_TEXT_CACHE == "data/text_store"
    resolved = resolve_text_store_root(args.text_cache)
    assert resolved == default_text_store_root()
    assert resolved.parts[-2:] == ("data", "text_store")


def test_judge_reads_notice_batch_from_store(tmp_path: Path) -> None:
    """공유 저장소의 ``notices/`` 새 배치 공고를 읽는다."""
    judge = _judge_module()
    _write_notice(tmp_path, ["적격심사 기준에 따른다.", "통과점수는 80점이다."], legacy=False)

    segments, state = judge._cached_segments(tmp_path, BID_NO, ORDER)

    assert state == "ok"
    assert [(item.file_name, item.location, item.text) for item in segments] == [
        ("공고문.pdf", "쪽 1", "적격심사 기준에 따른다."),
        ("공고문.pdf", "쪽 2", "통과점수는 80점이다."),
    ]


def test_judge_reads_explicit_legacy_flat_dir(tmp_path: Path) -> None:
    """옛 평면 디렉터리를 명시로 주면 기존처럼 읽는다."""
    judge = _judge_module()
    _write_notice(tmp_path, ["적격심사 기준에 따른다."], legacy=True)

    segments, state = judge._cached_segments(tmp_path, BID_NO, ORDER)

    assert state == "ok"
    assert [item.text for item in segments] == ["적격심사 기준에 따른다."]


def test_judge_prefers_notice_batch_over_legacy_file(tmp_path: Path) -> None:
    """새 배치와 옛 평면 배치가 모두 있으면 새 배치를 쓴다."""
    judge = _judge_module()
    _write_notice(tmp_path, ["옛 평면 배치 문단이다."], legacy=True)
    _write_notice(tmp_path, ["새 배치 문단이다."], legacy=False)

    segments, state = judge._cached_segments(tmp_path, BID_NO, ORDER)

    assert state == "ok"
    assert [item.text for item in segments] == ["새 배치 문단이다."]


def test_judge_cache_states_are_unchanged_for_notice_batch(tmp_path: Path) -> None:
    """새 배치에서도 부재·손상·형식 오류 상태를 그대로 나눈다."""
    judge = _judge_module()

    assert judge._cached_segments(tmp_path, BID_NO, ORDER) == ([], "missing")

    broken = tmp_path / "notices" / f"{BID_NO}_{ORDER}.json.gz"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"broken gzip payload")
    assert judge._cached_segments(tmp_path, BID_NO, ORDER) == ([], "corrupt")

    broken.write_bytes(gzip.compress(json.dumps({"units": {"text": "형식 오류"}}).encode("utf-8")))
    assert judge._cached_segments(tmp_path, BID_NO, ORDER) == ([], "bad_format")


def test_survey_default_texts_dir_is_shared_store(monkeypatch: Any, tmp_path: Path) -> None:
    """``--texts-dir`` 를 주지 않으면 주 저장소 공유 저장소를 훑는다."""
    from scripts.text_store import default_text_store_root, resolve_text_store_root

    survey = _survey_module()
    monkeypatch.delenv("TEXT_STORE_ROOT", raising=False)

    args = survey._build_parser().parse_args(["--out", str(tmp_path / "sample.csv")])

    assert survey.DEFAULT_TEXTS_DIR == "data/text_store"
    resolved = resolve_text_store_root(args.texts_dir)
    assert resolved == default_text_store_root()
    assert resolved.parts[-2:] == ("data", "text_store")


def test_survey_collects_notice_batch(tmp_path: Path, monkeypatch: Any) -> None:
    """공유 저장소의 ``notices/`` 새 배치 공고에서 탐지 문장을 모은다."""
    from src.app.core.config import settings

    survey = _survey_module()
    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)
    _write_notice(tmp_path, ["제1조 목적", PAYMENT_DEDUCTION_TEXT], legacy=False)

    detections = survey.collect_detections(tmp_path)

    assert [item.document for item in detections] == [f"{BID_NO}_{ORDER}"]
    assert PAYMENT_DEDUCTION_TEXT in detections[0].quote


def test_survey_collects_explicit_legacy_flat_dir(tmp_path: Path, monkeypatch: Any) -> None:
    """옛 평면 디렉터리를 명시로 주면 기존처럼 그 디렉터리를 훑는다."""
    from src.app.core.config import settings

    survey = _survey_module()
    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)
    _write_notice(tmp_path, [PAYMENT_DEDUCTION_TEXT], legacy=True)

    detections = survey.collect_detections(tmp_path)

    assert [item.document for item in detections] == [f"{BID_NO}_{ORDER}"]


def test_survey_lists_each_document_once_when_both_layouts_exist(tmp_path: Path) -> None:
    """새 배치와 옛 평면 배치가 겹치면 새 배치 하나만 남긴다."""
    survey = _survey_module()
    _write_notice(tmp_path, ["옛 평면 배치 문단이다."], legacy=True)
    _write_notice(tmp_path, ["새 배치 문단이다."], legacy=False)

    assert survey.notice_files(tmp_path) == [tmp_path / "notices" / f"{BID_NO}_{ORDER}.json.gz"]
    assert survey.document_file(tmp_path, f"{BID_NO}_{ORDER}") == (
        tmp_path / "notices" / f"{BID_NO}_{ORDER}.json.gz"
    )


def test_survey_recheck_reads_notice_batch(tmp_path: Path, monkeypatch: Any) -> None:
    """재확인 단계도 같은 저장소에서 표본 문서를 다시 읽는다."""
    from src.app.core.config import settings

    survey = _survey_module()
    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)
    _write_notice(tmp_path, [PAYMENT_DEDUCTION_TEXT], legacy=False)
    detections = survey.collect_detections(tmp_path)
    assert detections
    sample = tmp_path / "sample.csv"
    survey.write_csv(sample, survey.sample_rows(detections, 5, 20261207), SAMPLE_FIELDS)

    rows = survey.recheck_rows(tmp_path, sample)

    assert rows
    assert {row["detected_after"] for row in rows} == {"yes"}
    with sample.open(encoding="utf-8", newline="") as handle:
        first = next(csv.DictReader(handle))
    assert first["document"] == f"{BID_NO}_{ORDER}"
