"""judge_coverage 자동 DB 메타 조회 시험 (2026-12-22).

운영 DB 를 쓰지 않고 가짜 load_db_meta 로만 검증합니다. 새 심볼 import 는 기준
코드에서 수집 오류가 나지 않도록 시험 함수 안에서 합니다.
"""

from __future__ import annotations

import gzip
import json
from datetime import date
from pathlib import Path
from typing import Any

KEY_A = "R26BK90000001_000"
KEY_B = "R26BK90000002_000"


def _write_notice(root: Path, key: str) -> None:
    bid_no, order = key.rsplit("_", 1)
    path = root / "notices" / f"{bid_no}_{order}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"units": [["공고문.hwp#문단 1", "적격심사 기준 문구"]]}
    path.write_bytes(gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8")))


def _write_population(path: Path, keys: list[str]) -> Path:
    path.write_text("\n".join(keys) + "\n", encoding="utf-8")
    return path


def _meta_value() -> Any:
    from scripts.judge_dump import NoticeMeta

    return NoticeMeta(
        notice_date=date(2026, 1, 5),
        estimated_price=100_000_000,
        registration_standard="별표",
        registration_method_name="적격심사",
    )


def _install_meta_only_judge(monkeypatch: Any) -> list[Any]:
    from scripts.judge_coverage import ReclassVerdict

    seen: list[Any] = []

    def fake_judge_pairs(pairs: Any, meta: Any = None, *, judge: Any = None) -> Any:
        seen.append(meta)
        covered = meta is not None and meta.registration_standard == "별표"
        return ReclassVerdict(
            verdict="qualification",
            reason="시험",
            rule_key="SERVC_TEST_KEY" if covered else None,
        )

    monkeypatch.setattr("scripts.judge_coverage.judge_pairs", fake_judge_pairs)
    return seen


def test_main_without_meta_loads_db_meta_automatically(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    from scripts.judge_coverage import main

    store = tmp_path / "text_store"
    for key in (KEY_A, KEY_B):
        _write_notice(store, key)
    population = _write_population(tmp_path / "population.txt", [KEY_A, KEY_B])
    out_path = tmp_path / "coverage.json"
    calls: list[list[str]] = []
    meta = _meta_value()

    def fake_load_db_meta(keys: list[str]) -> dict[str, Any]:
        calls.append(list(keys))
        return {KEY_A: meta, KEY_B: meta}

    monkeypatch.setattr("scripts.judge_coverage.load_db_meta", fake_load_db_meta, raising=False)
    seen = _install_meta_only_judge(monkeypatch)

    rc = main(
        [
            "--text-store",
            str(store),
            "--population",
            str(population),
            "--out",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()

    assert rc == 0, captured.err
    assert calls == [[KEY_A, KEY_B]]
    assert all(item is not None for item in seen)
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["population"] == 2
    assert payload["covered"] == 2
    assert payload.get("missing_meta_count") == 0
    assert payload.get("missing_meta_keys") == []
    assert "경고" not in captured.err


def test_main_warns_and_records_keys_when_db_meta_is_partial(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    from scripts.judge_coverage import main

    store = tmp_path / "text_store"
    for key in (KEY_A, KEY_B):
        _write_notice(store, key)
    population = _write_population(tmp_path / "population.txt", [KEY_A, KEY_B])
    out_path = tmp_path / "coverage.json"
    meta = _meta_value()

    monkeypatch.setattr(
        "scripts.judge_coverage.load_db_meta",
        lambda keys: {KEY_A: meta},
        raising=False,
    )
    _install_meta_only_judge(monkeypatch)

    rc = main(
        [
            "--text-store",
            str(store),
            "--population",
            str(population),
            "--out",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()

    assert rc == 0, captured.err
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["covered"] == 1
    assert payload.get("missing_meta_count") == 1
    assert payload.get("missing_meta_keys") == [KEY_B]
    assert "경고" in captured.err
    assert KEY_B in captured.err


def test_main_fails_when_db_meta_load_raises(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    from scripts.judge_coverage import main

    store = tmp_path / "text_store"
    _write_notice(store, KEY_A)
    population = _write_population(tmp_path / "population.txt", [KEY_A])
    out_path = tmp_path / "coverage.json"

    def fail_load(keys: list[str]) -> dict[str, Any]:
        raise RuntimeError("DB 연결 실패")

    monkeypatch.setattr("scripts.judge_coverage.load_db_meta", fail_load, raising=False)
    _install_meta_only_judge(monkeypatch)

    rc = main(
        [
            "--text-store",
            str(store),
            "--population",
            str(population),
            "--out",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()

    assert rc != 0
    assert not out_path.exists()
    assert "DB" in captured.err or "공고 정보" in captured.err


def test_main_fails_when_db_meta_is_empty_for_nonempty_population(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    from scripts.judge_coverage import main

    store = tmp_path / "text_store"
    _write_notice(store, KEY_A)
    population = _write_population(tmp_path / "population.txt", [KEY_A])
    out_path = tmp_path / "coverage.json"

    monkeypatch.setattr("scripts.judge_coverage.load_db_meta", lambda keys: {}, raising=False)
    _install_meta_only_judge(monkeypatch)

    rc = main(
        [
            "--text-store",
            str(store),
            "--population",
            str(population),
            "--out",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()

    assert rc != 0
    assert not out_path.exists()
    assert "DB" in captured.err or "공고 정보" in captured.err


def test_main_with_explicit_meta_keeps_file_only_behavior(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    from scripts.judge_coverage import main

    store = tmp_path / "text_store"
    for key in (KEY_A, KEY_B):
        _write_notice(store, key)
    population = _write_population(tmp_path / "population.txt", [KEY_A, KEY_B])
    out_path = tmp_path / "coverage.json"
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(
        json.dumps(
            {
                KEY_A: {
                    "notice_date": "2026-01-05",
                    "estimated_price": 100000000,
                    "registration_standard": "별표",
                    "registration_method_name": "적격심사",
                },
                KEY_B: {
                    "notice_date": "2026-01-05",
                    "estimated_price": 100000000,
                    "registration_standard": "별표",
                    "registration_method_name": "적격심사",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def forbidden_load_db_meta(keys: list[str]) -> dict[str, Any]:
        raise AssertionError("--meta 명시 시 DB 메타를 읽으면 안 됩니다.")

    monkeypatch.setattr(
        "scripts.judge_coverage.load_db_meta",
        forbidden_load_db_meta,
        raising=False,
    )
    _install_meta_only_judge(monkeypatch)

    rc = main(
        [
            "--text-store",
            str(store),
            "--meta",
            str(meta_path),
            "--population",
            str(population),
            "--out",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()

    assert rc == 0, captured.err
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["covered"] == 2
    assert payload.get("missing_meta_count") == 0
    assert payload.get("missing_meta_keys") == []
    assert "경고" not in captured.err
