"""대가 삭감(payment_deduction) 탐지 표본 조사 도구.

실제 공고 첨부 텍스트(.cache/manual_eval/texts/*.json.gz)에 공개 스캔 함수를
돌려 payment_deduction 탐지 문장을 모으고, 시드 고정 무작위 표본을 CSV 로
남깁니다. 수정 뒤에는 같은 표본 CSV 를 다시 돌려 탐지 유지 여부를 비교합니다.

사용 예:
  uv run python scripts/copilot_payment_deduction_survey.py \
      --texts-dir .cache/manual_eval/texts \
      --out .cache/p1/payment_deduction_sample_100.csv \
      --sample-size 100 --seed 20261207
  uv run python scripts/copilot_payment_deduction_survey.py \
      --texts-dir .cache/manual_eval/texts \
      --recheck .cache/p1/payment_deduction_sample_100.csv \
      --out .cache/p1/payment_deduction_sample_100_after.csv
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import random
import sys
from dataclasses import dataclass
from pathlib import Path

from src.app.core.config import settings
from src.app.services.attachments.extract import TextUnit
from src.app.services.copilot.risk_scan import PAYMENT_DEDUCTION, scan_risks

CONTRACT_KIND = "service"
CONTRACT_SCOPE = "national"


@dataclass(frozen=True)
class Detection:
    document: str
    unit_index: int
    unit_text: str
    quote: str
    level: str


MAX_UNIT_TEXT = 2000


def _document_name(path: Path) -> str:
    name = path.name
    return name[:-8] if name.endswith(".json.gz") else path.stem


def _load_units(path: Path) -> list[TextUnit]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    units: list[TextUnit] = []
    for index, entry in enumerate(payload.get("units", []), start=1):
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        location = str(entry[0])
        text = str(entry[1])
        unit_type = "cell" if "#표" in location or "셀" in location else "page"
        units.append(TextUnit(unit_type, index, text))
    return units


def scan_document(path: Path) -> list[Detection]:
    units = _load_units(path)
    findings = scan_risks(
        units,
        contract_kind=CONTRACT_KIND,
        contract_scope=CONTRACT_SCOPE,
    )
    unit_text = {unit.index: unit.text for unit in units}
    return [
        Detection(
            _document_name(path),
            int(finding.location.get("index", 0)),
            unit_text.get(int(finding.location.get("index", 0)), "")[:MAX_UNIT_TEXT],
            finding.quote,
            finding.level,
        )
        for finding in findings
        if finding.clause == PAYMENT_DEDUCTION
    ]


def collect_detections(texts_dir: Path) -> list[Detection]:
    detections: list[Detection] = []
    for path in sorted(texts_dir.glob("*.json.gz")):
        if not path.name.startswith("R"):
            continue
        try:
            detections.extend(scan_document(path))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
            print(f"skip {path.name}: {error}", file=sys.stderr)
    return detections


def write_csv(path: Path, rows: list[dict[str, str]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def sample_rows(detections: list[Detection], sample_size: int, seed: int) -> list[dict[str, str]]:
    rng = random.Random(seed)  # noqa: S311  # nosec B311 - 표본 추첨용이며 보안 용도가 아닙니다.
    pool = list(detections)
    rng.shuffle(pool)
    picked = pool[:sample_size]
    return [
        {
            "document": item.document,
            "unit_index": str(item.unit_index),
            "quote": item.quote,
            "level_before": item.level,
            "unit_text": item.unit_text,
            "verdict": "",
            "note": "",
        }
        for item in picked
    ]


def recheck_rows(texts_dir: Path, sample_csv: Path) -> list[dict[str, str]]:
    with sample_csv.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    cache: dict[str, set[str]] = {}
    for row in rows:
        document = row["document"]
        if document not in cache:
            path = texts_dir / f"{document}.json.gz"
            detected = {item.quote for item in scan_document(path)} if path.exists() else set()
            cache[document] = detected
        row["detected_after"] = "yes" if row["quote"] in cache[document] else "no"
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--texts-dir", type=Path, default=Path(".cache/manual_eval/texts"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sample-size", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--recheck", type=Path, default=None)
    args = parser.parse_args()

    settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED = True

    if args.recheck is not None:
        rows = recheck_rows(args.texts_dir, args.recheck)
        fieldnames = list(rows[0].keys()) if rows else ["document", "quote"]
        write_csv(args.out, rows, fieldnames)
        kept = sum(1 for row in rows if row.get("detected_after") == "yes")
        print(f"recheck {len(rows)} rows, still detected {kept}")
        return 0

    detections = collect_detections(args.texts_dir)
    print(f"documents scanned, detections {len(detections)}")
    rows = sample_rows(detections, args.sample_size, args.seed)
    write_csv(
        args.out,
        rows,
        ["document", "unit_index", "quote", "level_before", "unit_text", "verdict", "note"],
    )
    print(f"sample {len(rows)} written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
