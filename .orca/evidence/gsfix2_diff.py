"""b1f4098b 판정과 GSREV2 수정 뒤 판정을 비교해 변경 공고 근거 표를 만듭니다.

사용: uv run python .orca/evidence/gsfix2_diff.py
입력: .orca/evidence/gsfix_head2.jsonl(b1f4098b), .orca/evidence/gsfix2_head.jsonl(수정 뒤)
출력: .orca/evidence/gsfix2_changed.tsv
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.app.services import method_reclass_rules as m  # noqa: E402
from src.app.services.evaluation_rules import LOCAL_RULES  # noqa: E402

CACHE = Path("/Users/kwanbum/Documents/korea_IT/langchain_ai_vision/refac_bid_box/.cache/k2/texts")
DATES = json.loads((ROOT / ".orca/evidence/noannex_dates.json").read_text(encoding="utf-8"))


def load(path: Path) -> dict[str, dict[str, object]]:
    return {
        str(row["notice"]): row
        for row in map(json.loads, path.read_text(encoding="utf-8").splitlines())
    }


def segments(notice: str) -> list[m.TextSegment]:
    with gzip.open(CACHE / f"{notice}.json.gz", "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    out: list[m.TextSegment] = []
    for unit in payload.get("units", []):
        location, text = str(unit[0]), str(unit[1])
        file_name, _sep, _tail = location.rpartition("#")
        out.append(m.TextSegment(file_name=file_name or location, location=location, text=text))
    return out


def rate(rule_id: str, band: int | None) -> str:
    rule = next((item for item in LOCAL_RULES if item.rule_id == rule_id), None)
    if rule is None:
        return ""
    return ",".join(str(value) for value in sorted(m._local_rule_band_lwlt_rates(rule, band)))


def citation(prepared: list[tuple[m.TextSegment, m._NormalizedText]], band: int | None) -> str:
    """공고 문서가 인용한 구간 문장을 찾아 돌려줍니다."""
    if band is None:
        return ""
    for segment, text in prepared:
        if m._document_kind(segment.file_name) not in m._LOCAL_PRINTED_DOCS:
            continue
        previous = ""
        for sentence in m._local_sentences(text):
            bands = {
                int(match.group(1)) * 100_000_000
                for match in m._LOCAL_PRINTED_BAND_UPPER.finditer(sentence)
            }
            if band in bands and (
                "적격심사" in sentence
                or m._LOCAL_ANNEX_REF.search(sentence) is not None
                or m._LOCAL_ANNEX_REF.search(previous) is not None
            ):
                return f"{segment.file_name}#{segment.location}|{previous[-40:]}|{sentence[:160]}"
            previous = sentence
    return ""


def main() -> int:
    base = load(ROOT / ".orca/evidence/gsfix_head2.jsonl")
    head = load(ROOT / ".orca/evidence/gsfix2_head.jsonl")
    rows: list[list[str]] = []
    for notice, base_row in base.items():
        base_key = str(base_row["rule_key"] or "")
        head_key = str(head[notice]["rule_key"] or "")
        if base_key == head_key:
            continue
        prepared = m._dedupe_segments(segments(notice))
        band = m._local_printed_price_band(prepared)
        status = "gained" if not base_key else ("lost" if not head_key else "replaced")
        rows.append(
            [
                notice,
                str(DATES.get(notice) or ""),
                status,
                base_key,
                head_key,
                ",".join(str(value) for value in sorted(m._local_printed_lwlt_rates(prepared))),
                str(band or ""),
                rate(base_key, band),
                rate(head_key, band),
                "true" if m._local_declares_simple_labor_row(prepared) else "false",
                citation(prepared, band),
            ]
        )
    rows.sort(key=lambda row: row[0])
    out = ROOT / ".orca/evidence/gsfix2_changed.tsv"
    with out.open("w", encoding="utf-8") as handle:
        handle.write(
            "notice\tdate\tstatus\tbase_key\thead_key\tprinted_rate\tband\t"
            "base_rate\thead_rate\tdeclared\tcitation\n"
        )
        for row in rows:
            handle.write("\t".join(row).rstrip("\t") + "\n")
    print(f"{len(rows)}건 -> {out.relative_to(ROOT)}")
    for row in rows:
        print(
            row[0], row[2], f"{row[3]} -> {row[4]}", "band", row[6], "rates", row[7], "->", row[8]
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
