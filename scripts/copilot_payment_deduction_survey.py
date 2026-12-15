"""대가 삭감(payment_deduction) 탐지 표본 조사 도구.

실제 공고 첨부 텍스트를 공유 텍스트 저장소(주 저장소 ``data/text_store``)에서 읽어
공개 스캔 함수를 돌리고 payment_deduction 탐지 문장을 모은 뒤, 시드 고정 무작위
표본을 CSV 로 남깁니다. 수정 뒤에는 같은 표본 CSV 를 다시 돌려 탐지 유지 여부를
비교합니다.

저장소는 ``notices/<공고번호>_<차수>.json.gz`` 새 배치를 먼저 훑고, 옛 평면 배치
(``<저장소 루트>/<공고번호>_<차수>.json.gz``)를 그다음 훑습니다. 옛 캐시
디렉터리(``.cache/manual_eval/texts`` 등)를 ``--texts-dir`` 로 직접 주면 그
디렉터리의 평면 파일을 그대로 읽습니다. 기본값이 공유 저장소이므로 훑는 범위는
manual_eval 표본이 아니라 저장소 전체 공고입니다.

사용 예:
  uv run python scripts/copilot_payment_deduction_survey.py \
      --out .cache/p1/payment_deduction_sample_100.csv \
      --sample-size 100 --seed 20261207
  uv run python scripts/copilot_payment_deduction_survey.py \
      --texts-dir .cache/manual_eval/texts \
      --out .cache/p1/payment_deduction_sample_100.csv \
      --sample-size 100 --seed 20261207
  uv run python scripts/copilot_payment_deduction_survey.py \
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

from scripts.text_store import (
    DEFAULT_TEXT_STORE,
    NOTICES_DIRNAME,
    find_notice_file,
    resolve_text_store_root,
)
from src.app.core.config import settings
from src.app.services.attachments.extract import TextUnit
from src.app.services.copilot.risk_scan import PAYMENT_DEDUCTION, scan_risks

CONTRACT_KIND = "service"
CONTRACT_SCOPE = "national"
DEFAULT_TEXTS_DIR = DEFAULT_TEXT_STORE
"""``--texts-dir`` 기본값. 주 저장소 공유 텍스트 저장소(``data/text_store``)다."""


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


def notice_files(root: Path) -> list[Path]:
    """저장소 루트에서 공고 텍스트 파일을 모은다.

    ``notices/`` 새 배치를 먼저 두고 옛 평면 배치를 뒤에 붙인다. 같은 문서가
    양쪽에 있으면 새 배치 하나만 남긴다. 읽기 우선순위가
    ``scripts.text_store.find_notice_file`` 과 같다.
    """
    files: list[Path] = []
    seen: set[str] = set()
    for path in sorted((root / NOTICES_DIRNAME).glob("*.json.gz")) + sorted(root.glob("*.json.gz")):
        document = _document_name(path)
        if document in seen:
            continue
        seen.add(document)
        files.append(path)
    return files


def document_file(root: Path, document: str) -> Path | None:
    """문서 이름(``<공고번호>_<차수>``)으로 공고 텍스트 파일을 찾는다.

    새 배치를 먼저 보고, 없으면 같은 루트의 옛 평면 배치를 본다. 구분자가 없는
    이름은 저장소 루트의 평면 파일로만 찾는다.
    """
    bid_no, separator, order = document.rpartition("_")
    if not separator:
        candidate = root / f"{document}.json.gz"
        return candidate if candidate.is_file() else None
    return find_notice_file(root, bid_no, order)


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
    for path in notice_files(texts_dir):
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
            path = document_file(texts_dir, document)
            detected = {item.quote for item in scan_document(path)} if path is not None else set()
            cache[document] = detected
        row["detected_after"] = "yes" if row["quote"] in cache[document] else "no"
    return rows


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--texts-dir",
        type=Path,
        default=DEFAULT_TEXTS_DIR,
        help=(
            "공고 첨부 텍스트 저장소. 기본은 주 저장소 data/text_store 이며 notices/ "
            "새 배치를 먼저, 옛 평면 배치를 그다음 읽는다. 옛 평면 디렉터리를 주면 "
            "그 디렉터리의 *.json.gz 를 읽는다"
        ),
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sample-size", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--recheck", type=Path, default=None)
    return parser


def main() -> int:
    args = _build_parser().parse_args()
    texts_dir = resolve_text_store_root(args.texts_dir)

    settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED = True

    if args.recheck is not None:
        rows = recheck_rows(texts_dir, args.recheck)
        fieldnames = list(rows[0].keys()) if rows else ["document", "quote"]
        write_csv(args.out, rows, fieldnames)
        kept = sum(1 for row in rows if row.get("detected_after") == "yes")
        print(f"recheck {len(rows)} rows, still detected {kept}")
        return 0

    detections = collect_detections(texts_dir)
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
