#!/usr/bin/env python3
"""공유 텍스트 저장소 전체를 판정해 덤프 TSV 로 남기는 도구.

기존 작업별 임시 스크립트(`reclass_dump.py`)를 `scripts/` 정식 도구로 옮긴
것입니다. 공고 캐시(`data/text_store`)의 모든 공고를 `judge_notice_texts` 로
판정하고 `key`, `verdict`, `rule_key`, `rule_id` 네 열의 TSV 를 씁니다.

사용법:
    uv run python scripts/judge_dump.py --out .orca/evidence/dump.tsv
    uv run python scripts/judge_dump.py --meta .orca/evidence/meta.json --out dump.tsv
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.text_store import TextStore, resolve_text_store_root  # noqa: E402
from src.app.services.method_reclass_rules import (  # noqa: E402
    ReclassVerdict,
    TextSegment,
    judge_notice_texts,
)

SUFFIX = ".json.gz"
HASH_PREFIX = "sha256_"
DUMP_HEADER: tuple[str, ...] = ("key", "verdict", "rule_key", "rule_id")
_KEY_COLUMNS = {
    "key",
    "notice_key",
    "bid_ntce_no_ord",
    "공고번호_차수",
    "공고번호:차수",
    "공고키",
}
_VERDICT_COLUMNS = {"verdict", "판정", "판정결과"}
_RULE_KEY_COLUMNS = {"rule_key", "rulekey", "키", "기대 키"}
_RULE_ID_COLUMNS = {"rule_id", "ruleid", "규칙 id", "규칙_id"}
_BID_COLUMNS = {"bid_no", "bid_ntce_no", "공고번호"}
_ORD_COLUMNS = {"ord", "bid_ntce_ord", "차수"}
_NOTICE_DATE_KEYS = ("notice_date", "bid_ntce_dt", "bid_ntce_dt_date", "공고일")
_PRICE_KEYS = ("estimated_price", "presmptPrce", "presmpt_prce", "추정가격")
_STANDARD_KEYS = ("registration_standard", "sucsfbidMthdAppStd")
_METHOD_KEYS = ("registration_method_name", "sucsfbidMthdNm")


@dataclass(frozen=True)
class NoticeMeta:
    """판정에 함께 넘기는 공고 메타데이터입니다."""

    notice_date: date | None = None
    estimated_price: int | None = None
    registration_standard: str | None = None
    registration_method_name: str | None = None


@dataclass(frozen=True)
class DumpRow:
    key: str
    verdict: str
    rule_key: str
    rule_id: str


def normalize_key(value: str) -> str:
    """공고 키를 `공고번호_차수` 꼴로 맞춥니다."""
    key = str(value).strip()
    if not key:
        return ""
    if key.endswith(SUFFIX):
        key = key[: -len(SUFFIX)]
    key = Path(key).name
    if ":" in key:
        bid_no, _, order = key.rpartition(":")
        return f"{bid_no}_{order}" if bid_no and order else key
    return key


def split_key(value: str) -> tuple[str, str] | None:
    key = normalize_key(value)
    if "_" not in key:
        return None
    bid_no, order = key.rsplit("_", 1)
    if not bid_no or not order:
        return None
    return bid_no, order


def parse_day(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_price(value: Any) -> int | None:
    if value is None:
        return None
    try:
        price = int(Decimal(str(value).replace(",", "").replace("원", "").strip()))
    except (InvalidOperation, ValueError):
        return None
    return price if price > 0 else None


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _first(record: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in record and record[key] not in (None, ""):
            return record[key]
    return None


def _meta_from_record(record: Mapping[str, Any]) -> NoticeMeta:
    raw = record.get("raw_data")
    sources: list[Mapping[str, Any]] = [record]
    if isinstance(raw, Mapping):
        sources.append(raw)
    elif isinstance(raw, str):
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(raw)
            if isinstance(parsed, Mapping):
                sources.append(parsed)

    def pick(keys: Sequence[str]) -> Any:
        for source in sources:
            value = _first(source, keys)
            if value is not None:
                return value
        return None

    return NoticeMeta(
        notice_date=parse_day(pick(_NOTICE_DATE_KEYS)),
        estimated_price=_parse_price(pick(_PRICE_KEYS)),
        registration_standard=_clean_text(pick(_STANDARD_KEYS)),
        registration_method_name=_clean_text(pick(_METHOD_KEYS)),
    )


def _meta_key(record: Mapping[str, Any]) -> str:
    key = record.get("key") or record.get("notice_key")
    if key:
        return normalize_key(str(key))
    bid_no = record.get("bid_no") or record.get("bid_ntce_no")
    order = record.get("ord") or record.get("bid_ntce_ord")
    if bid_no and order:
        return normalize_key(f"{bid_no}_{order}")
    return ""


def load_meta(path: Path | None) -> dict[str, NoticeMeta]:
    """메타 JSON 을 읽어 키별 `NoticeMeta` 로 돌려줍니다."""
    if path is None:
        return {}
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    records: list[Mapping[str, Any]] = []
    if isinstance(payload, list):
        records = [item for item in payload if isinstance(item, Mapping)]
    elif isinstance(payload, Mapping):
        nested = payload.get("notices")
        if isinstance(nested, list):
            records = [item for item in nested if isinstance(item, Mapping)]
        elif isinstance(nested, Mapping):
            records = [
                {"key": key, **value} if isinstance(value, Mapping) else {"key": key}
                for key, value in nested.items()
            ]
        else:
            for key, value in payload.items():
                if isinstance(value, Mapping):
                    records.append({"key": key, **value})
    metas: dict[str, NoticeMeta] = {}
    for record in records:
        key = _meta_key(record)
        if not key:
            continue
        metas[key] = _meta_from_record(record)
    return metas


def iter_store_keys(root: Path) -> list[str]:
    """텍스트 저장소의 공고 키를 정렬해 돌려줍니다."""
    keys: set[str] = set()
    notices = root / "notices"
    if notices.is_dir():
        for path in notices.rglob(f"*{SUFFIX}"):
            keys.add(path.name[: -len(SUFFIX)])
    if root.is_dir():
        for path in root.glob(f"*{SUFFIX}"):
            name = path.name[: -len(SUFFIX)]
            if name.startswith(HASH_PREFIX):
                continue
            keys.add(name)
    return sorted(keys)


def units_to_segments(pairs: Sequence[tuple[str, str]]) -> list[TextSegment]:
    segments: list[TextSegment] = []
    for loc, content in pairs:
        file_name, _, location = loc.partition("#")
        segments.append(TextSegment(file_name=file_name, location=location, text=content))
    return segments


def judge_pairs(
    pairs: Sequence[tuple[str, str]],
    meta: NoticeMeta | None = None,
    *,
    judge: Callable[..., ReclassVerdict] = judge_notice_texts,
) -> ReclassVerdict:
    info = meta or NoticeMeta()
    return judge(
        units_to_segments(pairs),
        notice_date=info.notice_date,
        estimated_price=info.estimated_price,
        registration_standard=info.registration_standard,
        registration_method_name=info.registration_method_name,
    )


def dump_notices(
    text_store_root: Path,
    *,
    metas: Mapping[str, NoticeMeta] | None = None,
    keys: Sequence[str] | None = None,
    judge: Callable[..., ReclassVerdict] = judge_notice_texts,
) -> dict[str, DumpRow]:
    """텍스트 저장소 전체(또는 지정 키)를 판정해 `DumpRow` 사전을 만듭니다."""
    root = Path(text_store_root)
    cache = TextStore(root)
    target_keys = list(keys) if keys is not None else iter_store_keys(root)
    rows: dict[str, DumpRow] = {}
    metadata = metas or {}
    for raw_key in target_keys:
        key = normalize_key(raw_key)
        parts = split_key(key)
        if parts is None:
            continue
        bid_no, order = parts
        pairs = cache.load_notice(bid_no, order)
        if pairs is None:
            continue
        verdict = judge_pairs(pairs, metadata.get(key), judge=judge)
        rows[key] = DumpRow(
            key=key,
            verdict=str(getattr(verdict, "verdict", "") or ""),
            rule_key=str(getattr(verdict, "rule_key", "") or ""),
            rule_id=str(getattr(verdict, "rule_id", "") or ""),
        )
    return rows


def _clean_field(value: str) -> str:
    return str(value or "").replace("\t", " ").replace("\r", " ").replace("\n", " ")


def write_dump(path: Path, rows: Mapping[str, DumpRow]) -> None:
    lines = ["\t".join(DUMP_HEADER)]
    for key in sorted(rows):
        row = rows[key]
        lines.append(
            "\t".join(
                _clean_field(value) for value in (row.key, row.verdict, row.rule_key, row.rule_id)
            )
        )
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _column_map(header: Sequence[str]) -> dict[str, int] | None:
    lowered = [item.strip().lower() for item in header]
    if not any(
        name in _KEY_COLUMNS
        or name in _VERDICT_COLUMNS
        or name in _RULE_KEY_COLUMNS
        or name in _BID_COLUMNS
        for name in lowered
    ):
        return None

    def index_of(names: set[str]) -> int | None:
        for index, name in enumerate(lowered):
            if name in names:
                return index
        return None

    mapping: dict[str, int] = {}
    key_index = index_of(_KEY_COLUMNS)
    if key_index is not None:
        mapping["key"] = key_index
    bid_index = index_of(_BID_COLUMNS)
    ord_index = index_of(_ORD_COLUMNS)
    if bid_index is not None and ord_index is not None:
        mapping["bid"] = bid_index
        mapping["ord"] = ord_index
    verdict_index = index_of(_VERDICT_COLUMNS)
    if verdict_index is not None:
        mapping["verdict"] = verdict_index
    rule_key_index = index_of(_RULE_KEY_COLUMNS)
    if rule_key_index is not None:
        mapping["rule_key"] = rule_key_index
    rule_id_index = index_of(_RULE_ID_COLUMNS)
    if rule_id_index is not None:
        mapping["rule_id"] = rule_id_index
    return mapping


def _pick_column(values: Sequence[str], mapping: Mapping[str, int], name: str) -> str:
    index = mapping.get(name)
    if index is None or index >= len(values):
        return ""
    return values[index].strip()


def read_dump(path: Path) -> dict[str, DumpRow]:
    """덤프 TSV 를 읽어 키별 `DumpRow` 사전으로 돌려줍니다."""
    text = Path(path).read_text(encoding="utf-8")
    lines = [
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]
    if not lines:
        return {}
    first = lines[0].split("\t")
    mapping = _column_map(first)
    if mapping is not None:
        data_lines = lines[1:]
    else:
        mapping = {"key": 0, "verdict": 1, "rule_key": 2, "rule_id": 3}
        data_lines = lines
    rows: dict[str, DumpRow] = {}
    for line in data_lines:
        values = line.split("\t")
        key = _pick_column(values, mapping, "key")
        if not key and "bid" in mapping and "ord" in mapping:
            key = f"{_pick_column(values, mapping, 'bid')}_{_pick_column(values, mapping, 'ord')}"
        key = normalize_key(key)
        if not key:
            continue
        rows[key] = DumpRow(
            key=key,
            verdict=_pick_column(values, mapping, "verdict"),
            rule_key=_pick_column(values, mapping, "rule_key"),
            rule_id=_pick_column(values, mapping, "rule_id"),
        )
    return rows


def load_db_meta(keys: Sequence[str]) -> dict[str, NoticeMeta]:
    """공고 키 목록의 판정 메타를 읽기 전용 DB 조회로 채웁니다."""
    if not keys:
        return {}
    try:
        from sqlalchemy import bindparam
        from sqlalchemy import text as sql_text

        from src.app.core.db import SessionLocal
    except Exception:
        return {}
    bid_nos = sorted({parts[0] for key in keys if (parts := split_key(key))})
    if not bid_nos:
        return {}
    statement = sql_text(
        "SELECT bid_ntce_no, bid_ntce_ord, bid_ntce_dt, raw_data "
        "FROM bid_announcements WHERE bid_ntce_no IN :bid_nos"
    ).bindparams(bindparam("bid_nos", expanding=True))
    metas: dict[str, NoticeMeta] = {}
    try:
        with SessionLocal() as session:
            for start in range(0, len(bid_nos), 500):
                chunk = bid_nos[start : start + 500]
                result = session.execute(statement, {"bid_nos": chunk}).mappings()
                for row in result:
                    key = normalize_key(f"{row['bid_ntce_no']}_{row['bid_ntce_ord']}")
                    metas[key] = _meta_from_record(
                        {
                            "bid_ntce_dt": row["bid_ntce_dt"],
                            "raw_data": row["raw_data"],
                        }
                    )
    except Exception:
        return {}
    return metas


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="텍스트 저장소 전체를 판정해 덤프 TSV 로 남깁니다."
    )
    parser.add_argument("--text-store", default=None, help="공고 첨부 텍스트 저장소 경로")
    parser.add_argument("--meta", default=None, help="공고 메타 JSON 경로")
    parser.add_argument("--out", required=True, help="출력 덤프 TSV 경로")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    root = resolve_text_store_root(args.text_store)
    if not root.is_dir():
        print(f"텍스트 저장소가 없습니다: {root}", file=sys.stderr)
        return 2
    keys = iter_store_keys(root)
    metas = load_meta(Path(args.meta)) if args.meta else load_db_meta(keys)
    rows = dump_notices(root, metas=metas, keys=keys)
    write_dump(Path(args.out), rows)
    print(f"판정 덤프 {len(rows)}건 -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
