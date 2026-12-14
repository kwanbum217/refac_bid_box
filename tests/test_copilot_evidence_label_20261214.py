"""코파일럿 근거 목록이 내부 열 이름 대신 한국어 표기로 보이는지 확인합니다."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_PATH = Path(__file__).resolve().parents[1] / "src/app/static/js/copilot-strategy.js"


def _render(entries: list[dict[str, str]]) -> list[str]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 를 사용할 수 없습니다")
    source = JS_PATH.read_text(encoding="utf-8")
    start = source.index("/* evidence-format:start */")
    end = source.index("/* evidence-format:end */")
    script = (
        source[start:end]
        + f"\nprocess.stdout.write(JSON.stringify({json.dumps(entries, ensure_ascii=False)}"
        ".map(formatEvidenceEntry)));"
    )
    result = subprocess.run(  # noqa: S603 - node 경로와 인자를 이 테스트가 직접 고정합니다
        [node, "-e", script], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_license_evidence_hides_internal_columns() -> None:
    rendered = _render(
        [
            {
                "source": "g2b_license_limit",
                "ref": "lmt_grp_no=1, lmt_sno=1",
                "value": "건물(시설)관리용역/1260",
            },
            {"source": "g2b_region", "ref": "lmt_sno=1", "value": "부산광역시"},
        ]
    )
    assert rendered == [
        "나라장터 면허 제한 · 건물(시설)관리용역/1260",
        "나라장터 참가 지역 · 부산광역시",
    ]
    assert all("lmt_" not in text and "g2b_" not in text for text in rendered)


def test_market_evidence_pairs_become_korean_labels() -> None:
    rendered = _render(
        [
            {
                "source": "win_interval",
                "ref": "scope=institution, institution_name=부산광역시 기장군, "
                "category=Servc, lwlt_rate=87.745, window_days=365",
                "value": "sample=36, p50=87.41%, p25=87.10%, p75=87.80%",
            },
            {
                "source": "openg",
                "ref": "bid_openg_results dminstt_nm=기장군, category=Servc, days=180",
                "value": "sample=12, avg_participants=48.3",
            },
        ]
    )
    assert rendered[0] == (
        "과거 낙찰 구간 · 표본 36, 중앙값 87.41%, 하위 25% 87.10%, 상위 25% 87.80% · "
        "기관 부산광역시 기장군, 업무 용역, 낙찰하한율 87.745, 최근 365일"
    )
    assert rendered[1] == "개찰 결과 · 표본 12, 평균 참가 48.3 · 기관 기장군, 업무 용역, 최근 180일"


def test_plain_korean_evidence_is_kept() -> None:
    rendered = _render(
        [
            {"source": "attachment", "ref": "쪽 3", "value": "계약기간 12개월"},
            {"source": "사용자 입력(지자체 기준 미확보)", "ref": "", "value": ""},
        ]
    )
    assert rendered == ["공고 첨부 · 계약기간 12개월 · 쪽 3", "사용자 입력(지자체 기준 미확보)"]


def test_attachment_location_becomes_korean() -> None:
    rendered = _render(
        [
            {"source": "attachment", "ref": "para:320", "value": "일방 해지 문구"},
            {"source": "attachment", "ref": "page:7", "value": "지체상금"},
            {"source": "attachment", "ref": "cell:t2:c5", "value": "배점표"},
        ]
    )
    assert rendered == [
        "공고 첨부 · 일방 해지 문구 · 문단 320",
        "공고 첨부 · 지체상금 · 쪽 7",
        "공고 첨부 · 배점표 · 표 2, 칸 5",
    ]
