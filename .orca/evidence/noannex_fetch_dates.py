"""원문 캐시 공고번호의 공고일을 읽기 전용 질의로 모읍니다.

공고일은 scripts/db_readonly_query.py 의 단일 SELECT 만 씁니다. 결과는
.orca/evidence/noannex_dates.json 에 {"공고번호_차수": "YYYY-MM-DD"} 로 남깁니다.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE = Path("/Users/kwanbum/Documents/korea_IT/langchain_ai_vision/refac_bid_box/.cache/k2/texts")
OUT = Path(__file__).resolve().parent / "noannex_dates.json"
CHUNK = 400


def fetch(names: list[str]) -> dict[str, str]:
    quoted = ",".join("'" + name + "'" for name in names)
    sql = (
        "SELECT bid_ntce_no, bid_ntce_ord, DATE(bid_ntce_dt) AS d "  # noqa: S608 - 로컬 캐시 파일명
        f"FROM bid_announcements WHERE bid_ntce_no IN ({quoted})"
    )
    proc = subprocess.run(  # noqa: S603 - 고정 인자 목록
        [  # noqa: S607 - uv 는 PATH 에서 찾습니다
            "uv",
            "run",
            "python",
            "scripts/db_readonly_query.py",
            "--sql",
            sql,
            "--format",
            "json",
            "--limit",
            "0",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"질의 실패: {proc.stderr[-400:]}")
    rows = json.loads(proc.stdout)
    return {f"{row['bid_ntce_no']}_{row['bid_ntce_ord']}": row["d"] for row in rows if row.get("d")}


def main() -> int:
    sys.path.insert(0, str(ROOT))
    notices = sorted(path.name[: -len(".json.gz")] for path in CACHE.glob("*.json.gz"))
    numbers = sorted({notice.rsplit("_", 1)[0] for notice in notices})
    dates: dict[str, str] = {}
    for start in range(0, len(numbers), CHUNK):
        dates.update(fetch(numbers[start : start + CHUNK]))
        print(f"{start + CHUNK}/{len(numbers)}", flush=True)
    OUT.write_text(json.dumps(dates, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    missing = [notice for notice in notices if notice not in dates]
    print(f"공고 {len(notices)}건, 공고일 {len(dates)}건, 미확인 {len(missing)}건")
    print("미확인 예:", missing[:5])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
