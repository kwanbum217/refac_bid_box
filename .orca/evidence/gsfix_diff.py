"""기준 판정과 최종 HEAD 판정을 비교해 변경 공고 표와 요약을 만듭니다.

사용: uv run python .orca/evidence/gsfix_diff.py --base .orca/evidence/gssync_head.jsonl \
      --out .orca/evidence/gsfix_changed_head.tsv --summary .orca/evidence/gsfix_summary.json
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.app.services import method_reclass_rules as m  # noqa: E402
from src.app.services.evaluation_rules import LOCAL_RULES  # noqa: E402

CACHE = Path("/Users/kwanbum/Documents/korea_IT/langchain_ai_vision/refac_bid_box/.cache/k2/texts")
FLAG = {
    "R26BK01341171_000",
    "R25BK01230590_000",
    "R26BK01360712_000",
    "R26BK01364984_000",
    "R26BK01414607_000",
}
DATES = json.loads((ROOT / ".orca/evidence/noannex_dates.json").read_text(encoding="utf-8"))


def load(path: Path) -> dict[str, dict[str, object]]:
    return {
        str(row["notice"]): row
        for row in map(json.loads, path.read_text(encoding="utf-8").splitlines())
    }


def segments(notice: str) -> list[m.TextSegment]:
    with gzip.open(CACHE / f"{notice}.json.gz", "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    out = []
    for unit in payload.get("units", []):
        location, text = str(unit[0]), str(unit[1])
        file_name, _sep, _tail = location.rpartition("#")
        out.append(m.TextSegment(file_name=file_name or location, location=location, text=text))
    return out


def rule_rate(rule_id: str, band: int | None) -> str:
    rule = next((r for r in LOCAL_RULES if r.rule_id == rule_id), None)
    if rule is None:
        return ""
    return ",".join(str(rate) for rate in sorted(m._local_rule_band_lwlt_rates(rule, band)))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--summary")
    args = parser.parse_args()

    base = load(ROOT / args.base)
    head = load(ROOT / ".orca/evidence/gsfix_head2.jsonl")
    rows: list[list[str]] = []
    verdict_changes = 0
    for notice, base_row in base.items():
        base_key = str(base_row["rule_key"] or "")
        head_row = head[notice]
        head_key = str(head_row["rule_key"] or "")
        if base_row["verdict"] != head_row["verdict"]:
            verdict_changes += 1
        if base_key == head_key:
            continue
        prepared = m._dedupe_segments(segments(notice))
        printed = m._local_printed_lwlt_rates(prepared)
        band = m._local_printed_price_band(prepared)
        status = "gained" if not base_key else ("lost" if not head_key else "replaced")
        declared = m._local_declares_simple_labor_row(prepared)
        rows.append(
            [
                notice,
                str(DATES.get(notice) or ""),
                status,
                base_key,
                head_key,
                ",".join(str(rate) for rate in sorted(printed)),
                str(band or ""),
                rule_rate(base_key, band),
                rule_rate(head_key, band),
                "true" if declared else "false",
                "GSREV_FLAG" if notice in FLAG else "",
            ]
        )
    rows.sort(key=lambda row: (row[2], row[0]))
    out = ROOT / args.out
    with out.open("w", encoding="utf-8") as handle:
        handle.write(
            "notice\tdate\tstatus\tbase_key\thead_key\tprinted_rate\tband\t"
            "base_rate\thead_rate\tdeclared\tnote\n"
        )
        for row in rows:
            handle.write("\t".join(row).rstrip("\t") + "\n")
    counts = Counter(row[2] for row in rows)
    summary = {
        "base": args.base,
        "measured_notices": len(base),
        "base_keyed": sum(1 for row in base.values() if row["rule_key"]),
        "head_keyed": sum(1 for row in head.values() if row["rule_key"]),
        "gained": counts.get("gained", 0),
        "lost": counts.get("lost", 0),
        "replaced": counts.get("replaced", 0),
        "verdict_changes": verdict_changes,
        "flagged_changed": sum(1 for row in rows if row[10]),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.summary:
        (ROOT / args.summary).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
