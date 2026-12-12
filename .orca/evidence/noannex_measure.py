"""원문 캐시 전체를 지정한 코드 트리로 판정해 결과를 JSONL 로 남깁니다.

한 줄에 {"notice", "date", "verdict", "rule_key", "rule_id", "reason"} 를 적습니다.
공고일은 noannex_dates.json 을 쓰고, 날짜가 없는 파일은 notice_date 없이 판정합니다.
NOANNEX_CODE_ROOT 환경변수로 기준 코드 트리를 지정할 수 있습니다.
"""

from __future__ import annotations

import argparse
import gzip
import json
import multiprocessing as mp
import os
import sys
from datetime import date as date_cls
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = Path("/Users/kwanbum/Documents/korea_IT/langchain_ai_vision/refac_bid_box/.cache/k2/texts")
DATES = HERE / "noannex_dates.json"


def _judge(path_text: str) -> dict[str, object]:
    sys.path.insert(0, _CODE_ROOT or str(HERE.parents[1]))
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    path = Path(path_text)
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    segments: list[TextSegment] = []
    for unit in payload.get("units", []):
        if not isinstance(unit, (list, tuple)) or len(unit) != 2:
            continue
        location, text = str(unit[0]), str(unit[1])
        file_name, _sep, _tail = location.rpartition("#")
        segments.append(TextSegment(file_name=file_name or location, location=location, text=text))
    notice = path.name[: -len(".json.gz")]
    raw_date = _DATES.get(notice)
    notice_date = date_cls.fromisoformat(raw_date) if raw_date else None
    verdict = judge_notice_texts(segments, notice_date=notice_date)
    return {
        "notice": notice,
        "date": raw_date,
        "verdict": verdict.verdict,
        "rule_key": verdict.rule_key,
        "rule_id": verdict.rule_id,
        "reason": verdict.reason,
    }


_DATES: dict[str, str] = {}
_CODE_ROOT: str = ""


def _init(dates: dict[str, str], code_root: str) -> None:
    global _DATES, _CODE_ROOT
    _DATES = dates
    _CODE_ROOT = code_root


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--ids", help="공고번호 목록 파일(한 줄에 하나)")
    parser.add_argument("--jobs", type=int, default=8)
    args = parser.parse_args()
    root = os.environ.get("NOANNEX_CODE_ROOT", "")
    dates = json.loads(DATES.read_text(encoding="utf-8"))
    if args.ids:
        ids = [line.strip() for line in Path(args.ids).read_text(encoding="utf-8").split()]
        paths = [str(CACHE / f"{notice}.json.gz") for notice in ids]
    else:
        paths = [str(path) for path in sorted(CACHE.glob("*.json.gz"))]
    out = Path(args.out)
    with (
        out.open("w", encoding="utf-8") as handle,
        mp.Pool(args.jobs, initializer=_init, initargs=(dates, root)) as pool,
    ):
        for index, row in enumerate(pool.imap(_judge, paths, chunksize=64), 1):
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            if index % 5000 == 0:
                print(f"{index}/{len(paths)}", flush=True)
    print(f"완료 {len(paths)}건 -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
