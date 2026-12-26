#!/usr/bin/env python3
"""대상 업종 적격심사 모집단의 `rule_key` 커버리지를 측정하는 도구.

기존 작업별 임시 스크립트(`coverage.py`)를 `scripts/` 정식 도구로 옮긴 것입니다.
모집단 정의는 `scripts/reclass_batch.py` 의 `iter_core4_candidates` 를 그대로
재사용합니다. 판정은 공유 텍스트 저장소의 최신 차수 원문으로 돌립니다.

사용법:
    uv run python scripts/judge_coverage.py --out .orca/evidence/coverage.json
    uv run python scripts/judge_coverage.py --since 2026-01-01
    uv run python scripts/judge_coverage.py --population keys.txt
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.judge_dump import (  # noqa: E402
    DumpRow,
    NoticeMeta,
    judge_pairs,
    load_db_meta,
    load_meta,
    normalize_key,
    parse_day,
    split_key,
)
from scripts.text_store import TextStore, resolve_text_store_root  # noqa: E402
from src.app.services.method_reclass_rules import ReclassVerdict, judge_notice_texts  # noqa: E402

DEFAULT_SINCE = "2026-01-01"

INDUSTRY_ALL = "all"
INDUSTRY_CORE4 = "core4"
INDUSTRY_FACILITY = "facility"

# 2026-12-15 사용자 결정으로 4개 업종 적격심사 모집단 분모에서 빼는 공고번호입니다.
# 원문이 적격심사 기준을 지목하지 않았거나(태재대·한양사이버대·울산동구보건소),
# 원문상 최저가 낙찰이라 적격심사 대상이 아닌 공고(거제경찰서)입니다.
CORE4_USER_DECIDED_EXCLUSIONS: dict[str, str] = {
    "R26BK01680099": "태재대학교 원문 미지목(2026-12-15 사용자 결정)",
    "R26BK01726855": "태재대학교 원문 미지목(2026-12-15 사용자 결정)",
    "R26BK01783484": "한양사이버대학교 원문 미지목(2026-12-15 사용자 결정)",
    "R26BK01809122": "한양사이버대학교 원문 미지목(2026-12-15 사용자 결정)",
    "R26BK01277917": "거제경찰서 원문상 최저가라 적격심사 모집단 아님(2026-12-15 사용자 결정)",
    "R26BK01882137": "울산동구보건소 원문 미지목(2026-12-15 사용자 결정)",
}


@dataclass(frozen=True)
class Core4Coverage:
    total: int
    text_available: int
    covered: int
    covered_keys: tuple[str, ...]
    missing_text_keys: tuple[str, ...]
    missing_key_keys: tuple[str, ...]

    @property
    def rate(self) -> float:
        return self.covered / self.total if self.total else 0.0

    @property
    def rate_with_text(self) -> float:
        return self.covered / self.text_available if self.text_available else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "population": self.total,
            "text_available": self.text_available,
            "covered": self.covered,
            "rate": self.rate,
            "rate_with_text": self.rate_with_text,
            "covered_keys": list(self.covered_keys),
            "missing_text_keys": list(self.missing_text_keys),
            "missing_key_keys": list(self.missing_key_keys),
        }


def parse_since(value: str) -> datetime:
    day = parse_day(value)
    if day is None:
        raise ValueError(f"--since 형식이 잘못되었습니다: {value}")
    return datetime.combine(day, datetime.min.time())


def parse_until(value: str | None) -> datetime | None:
    if value is None:
        return None
    day = parse_day(value)
    if day is None:
        raise ValueError(f"--until 형식이 잘못되었습니다: {value}")
    return datetime.combine(day + timedelta(days=1), datetime.min.time())


def load_population_file(path: Path) -> list[str]:
    """키 목록 파일을 읽어 `공고번호_차수` 목록으로 돌려줍니다."""
    lines = [
        line.strip()
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not lines:
        return []
    header = [item.strip().lower() for item in lines[0].split("\t")]
    key_index: int | None = None
    bid_index: int | None = None
    ord_index: int | None = None
    data_lines = lines
    if header[0] in {"key", "notice_key", "공고번호_차수", "공고번호:차수"}:
        key_index = 0
        data_lines = lines[1:]
    elif header[0] in {"bid_no", "bid_ntce_no", "공고번호"}:
        bid_index = 0
        ord_index = 1 if len(header) > 1 else None
        data_lines = lines[1:]
    keys: list[str] = []
    seen: set[str] = set()
    for line in data_lines:
        fields = line.split("\t")
        if key_index is not None:
            raw_key = fields[key_index] if fields else ""
        elif bid_index is not None and ord_index is not None and len(fields) > ord_index:
            raw_key = f"{fields[bid_index]}_{fields[ord_index]}"
        else:
            raw_key = fields[0]
        key = normalize_key(raw_key)
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def is_user_decided_exclusion(key: str) -> bool:
    """사용자 결정으로 분모에서 빼는 공고인지 공고번호 단위로 가립니다."""
    parts = split_key(key)
    if parts is None:
        return False
    bid_no, _order = parts
    return bid_no in CORE4_USER_DECIDED_EXCLUSIONS


def apply_user_decided_exclusions(keys: Sequence[str]) -> list[str]:
    """정본 모집단 키 목록에서 사용자 결정 분모 제외 공고를 뺍니다."""
    return [normalize_key(key) for key in keys if not is_user_decided_exclusion(key)]


def load_population_keys(
    *,
    population_path: Path | None = None,
    since: str = DEFAULT_SINCE,
    until: str | None = None,
    industry: str = INDUSTRY_ALL,
) -> list[str]:
    """모집단 키 목록을 파일 또는 DB(읽기 전용)에서 가져와 분모 제외를 적용합니다."""
    if population_path is not None:
        return apply_user_decided_exclusions(load_population_file(population_path))
    from sqlalchemy.orm import Session

    from scripts.reclass_batch import iter_core4_candidates
    from src.app.core.db import SessionLocal
    from src.app.services.bid_queries import MODEL_INDUSTRY_CODES

    session: Session = SessionLocal()
    try:
        targets = iter_core4_candidates(
            session,
            since=parse_since(since),
            until=parse_until(until),
        )
        if industry != INDUSTRY_ALL:
            core4 = {
                target.bid_ntce_no
                for target in iter_core4_candidates(
                    session,
                    since=parse_since(since),
                    until=parse_until(until),
                    license_codes=MODEL_INDUSTRY_CODES,
                )
            }
            wanted = industry == INDUSTRY_CORE4
            targets = [t for t in targets if (t.bid_ntce_no in core4) == wanted]
    finally:
        session.close()
    return apply_user_decided_exclusions(
        [f"{target.bid_ntce_no}_{target.bid_ntce_ord}" for target in targets]
    )


def _meta_from_target(target: Any) -> NoticeMeta:
    raw = getattr(target, "raw_data", {}) or {}
    if not isinstance(raw, Mapping):
        raw = {}
    notice_date = parse_day(getattr(target, "bid_ntce_dt", None))
    price_value = raw.get("presmptPrce")
    price: int | None = None
    if price_value not in (None, ""):
        try:
            parsed = int(float(str(price_value).replace(",", "")))
        except ValueError:
            parsed = 0
        price = parsed if parsed > 0 else None
    standard = raw.get("sucsfbidMthdAppStd")
    method = raw.get("sucsfbidMthdNm")
    return NoticeMeta(
        notice_date=notice_date,
        estimated_price=price,
        registration_standard=standard.strip()
        if isinstance(standard, str) and standard.strip()
        else None,
        registration_method_name=method.strip()
        if isinstance(method, str) and method.strip()
        else None,
    )


def coverage_from_dump(keys: Sequence[str], rows: Mapping[str, DumpRow]) -> Core4Coverage:
    """판정 덤프 행으로 모집단 키 커버리지를 셉니다."""
    covered: list[str] = []
    missing_text: list[str] = []
    missing_key: list[str] = []
    for raw_key in keys:
        key = normalize_key(raw_key)
        row = rows.get(key)
        if row is None:
            missing_text.append(key)
        elif row.rule_key.strip():
            covered.append(key)
        else:
            missing_key.append(key)
    return Core4Coverage(
        total=len(keys),
        text_available=len(keys) - len(missing_text),
        covered=len(covered),
        covered_keys=tuple(covered),
        missing_text_keys=tuple(missing_text),
        missing_key_keys=tuple(missing_key),
    )


def measure_population(
    keys: Sequence[str],
    *,
    text_store_root: Path,
    metas: Mapping[str, NoticeMeta] | None = None,
    judge: Callable[..., ReclassVerdict] = judge_notice_texts,
) -> Core4Coverage:
    """모집단 키 목록을 현재 코드로 판정해 커버리지를 셉니다."""
    cache = TextStore(Path(text_store_root))
    metadata = metas or {}
    covered: list[str] = []
    missing_text: list[str] = []
    missing_key: list[str] = []
    for raw_key in keys:
        key = normalize_key(raw_key)
        parts = split_key(key)
        if parts is None:
            missing_text.append(key)
            continue
        bid_no, order = parts
        pairs = cache.load_notice(bid_no, order)
        if pairs is None:
            missing_text.append(key)
            continue
        verdict = judge_pairs(pairs, metadata.get(key), judge=judge)
        if str(getattr(verdict, "rule_key", "") or "").strip():
            covered.append(key)
        else:
            missing_key.append(key)
    return Core4Coverage(
        total=len(keys),
        text_available=len(keys) - len(missing_text),
        covered=len(covered),
        covered_keys=tuple(covered),
        missing_text_keys=tuple(missing_text),
        missing_key_keys=tuple(missing_key),
    )


def measure_targets(
    targets: Sequence[Any],
    *,
    text_store_root: Path,
    metas: Mapping[str, NoticeMeta] | None = None,
    judge: Callable[..., ReclassVerdict] = judge_notice_texts,
) -> Core4Coverage:
    keys: list[str] = []
    derived: dict[str, NoticeMeta] = {}
    for target in targets:
        key = normalize_key(f"{target.bid_ntce_no}_{target.bid_ntce_ord}")
        keys.append(key)
        derived[key] = _meta_from_target(target)
    if metas:
        derived.update(metas)
    return measure_population(keys, text_store_root=text_store_root, metas=derived, judge=judge)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="대상 업종 적격심사 키 커버리지를 측정합니다.")
    parser.add_argument("--text-store", default=None, help="공고 첨부 텍스트 저장소 경로")
    parser.add_argument("--meta", default=None, help="공고 메타 JSON 경로")
    parser.add_argument("--population", default=None, help="모집단 키 목록 파일(DB 대신)")
    parser.add_argument("--since", default=DEFAULT_SINCE, help="공고일 하한 YYYY-MM-DD")
    parser.add_argument("--until", default=None, help="공고일 상한 YYYY-MM-DD(포함)")
    parser.add_argument(
        "--industry",
        choices=(INDUSTRY_ALL, INDUSTRY_CORE4, INDUSTRY_FACILITY),
        default=INDUSTRY_ALL,
        help="DB 모집단을 4개 업종(core4)이나 그 밖의 시설관리(facility)로 좁힙니다",
    )
    parser.add_argument("--out", default=None, help="결과 JSON 경로, 생략하면 표준출력")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    root = resolve_text_store_root(args.text_store)
    try:
        keys = load_population_keys(
            population_path=Path(args.population) if args.population else None,
            since=args.since,
            until=args.until,
            industry=args.industry,
        )
    except Exception as exc:
        print(f"모집단을 읽을 수 없습니다: {exc}", file=sys.stderr)
        return 2
    missing_meta_keys: list[str] = []
    if args.meta:
        metas = load_meta(Path(args.meta))
    else:
        try:
            metas = load_db_meta(keys)
        except Exception as exc:
            print(f"공고 정보를 DB 에서 읽을 수 없습니다: {exc}", file=sys.stderr)
            return 3
        if keys and not metas:
            print(
                "공고 정보를 DB 에서 읽지 못했습니다: 결과를 만들지 않습니다.",
                file=sys.stderr,
            )
            return 3
        missing_meta_keys = [normalize_key(key) for key in keys if normalize_key(key) not in metas]
        if missing_meta_keys:
            print(
                "경고: DB 에서 공고 정보를 읽지 못한 공고 "
                f"{len(missing_meta_keys)}건: " + ", ".join(missing_meta_keys),
                file=sys.stderr,
            )
    coverage = measure_population(keys, text_store_root=root, metas=metas)
    payload = coverage.as_dict()
    payload["since"] = args.since
    payload["until"] = args.until
    payload["industry"] = args.industry
    payload["missing_meta_count"] = len(missing_meta_keys)
    payload["missing_meta_keys"] = missing_meta_keys
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
