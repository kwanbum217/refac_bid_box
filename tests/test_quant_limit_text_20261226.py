"""추천가 근거 문장의 정량평가 배점(가격 제외) 시험.

정본: .orca/capsules/task_quant_limit_text_20261226/capsule.yaml.
템플릿에서 함수를 그대로 떼어 node 로 실행하며, node 가 없는 환경에서는 건너뛴다.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "src/app/templates/bids/detail.html"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    NODE is None, reason="node 가 없어 템플릿 스크립트를 실행할 수 없음"
)

FUNCTIONS = (
    "escapeHtml",
    "activeQuantBand",
    "scoreText",
    "quantLimitText",
    "breakdownText",
    "boundReasonText",
)


def run_bound_reason(template_source: str, data: dict) -> str:
    """화면 스크립트의 boundReasonText 를 주어진 응답 값으로 실행한다."""
    sources = []
    for name in FUNCTIONS:
        start = template_source.index(f"function {name}(")
        end = template_source.index("\n    }", start) + len("\n    }")
        sources.append(template_source[start:end])
    script = "\n".join(sources) + (
        f"\nprocess.stdout.write(boundReasonText({json.dumps(data)}, 'min'));"
    )
    completed = subprocess.run(  # noqa: S603
        [NODE, "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    return completed.stdout


def _data(total_limit: str, price_item: dict | None, max_price_score: str | None) -> dict:
    items = [{"item_key": "management", "limit_kind": "score", "limit": "10"}]
    if price_item is not None:
        items.append({"item_key": "price", **price_item})
    return {
        "max_price_score": max_price_score,
        "pass_threshold": "85",
        "non_price_score": "20",
        "required_price_score": "65",
        "price_bounds": {"rate_low_percent": "97"},
        "quant_score_table": {
            "active_band_key": "active",
            "bands": [
                {"band_key": "other", "total_limit": "100", "items": []},
                {"band_key": "active", "total_limit": total_limit, "items": items},
            ],
        },
    }


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (_data("100", {"limit_kind": "price", "limit": "70"}, "70"), "30"),
        (_data("100", {"limit_kind": "price", "limit": "60"}, "60"), "40"),
        (_data("100", {"limit_kind": "price", "limit": "50"}, "50"), "50"),
        # 총점이 100 이 아닌 배점표.
        (_data("90", {"limit_kind": "price", "limit": "60"}, "60"), "30"),
        # 가격 항목이 없거나 한도를 쓸 수 없으면 max_price_score 를 쓴다.
        (_data("100", None, "70"), "30"),
        (_data("100", {"limit_kind": "price", "limit": None}, "70"), "30"),
        (_data("100", {"limit_kind": "range", "limit": "70"}, "55"), "45"),
    ],
)
def test_bound_reason_shows_quant_limit_without_price(data: dict, expected: str) -> None:
    sentence = run_bound_reason(TEMPLATE_PATH.read_text(encoding="utf-8"), data)

    assert f"정량평가 {expected}점, " in sentence


@pytest.mark.parametrize(
    "data",
    [
        _data("100", None, None),
        _data("100", {"limit_kind": "price", "limit": None}, None),
        {**_data("100", None, "70"), "quant_score_table": None},
    ],
)
def test_bound_reason_omits_quant_limit_when_unknown(data: dict) -> None:
    sentence = run_bound_reason(TEMPLATE_PATH.read_text(encoding="utf-8"), data)

    assert "정량평가 " not in sentence.split("귀사의")[0]
    assert "낙찰 통과점수 85점입니다." in sentence


def test_evaluation_warnings_keep_lower_bound_mismatch_only() -> None:
    """공고 하한율 불일치 경고는 보이고, 기본값 적용 안내는 계속 숨긴다."""
    template_source = TEMPLATE_PATH.read_text(encoding="utf-8")
    mismatch = (
        "공고 하한율(89.995%)이 별표 기본값(87.995%)과 일치하지 않아 공고 하한율을 우선 적용합니다."
    )
    default_notice = "공고에 낙찰하한율이 명시되지 않아 별표 기본값(87.995%)을 적용합니다."
    sources = []
    for name in ("escapeHtml", "renderEvaluationWarnings"):
        start = template_source.index(f"function {name}(")
        end = template_source.index("\n    }", start) + len("\n    }")
        sources.append(template_source[start:end])
    script = (
        "let html = '';\n"
        "const $ = () => ({ toggleClass() {}, html(value) { html = value; } });\n"
        + "\n".join(sources)
        + f"\nrenderEvaluationWarnings({json.dumps([mismatch, default_notice])});"
        + "\nprocess.stdout.write(html);"
    )
    shown = subprocess.run(  # noqa: S603
        [NODE, "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    ).stdout

    assert "일치하지 않아" in shown
    assert "명시되지 않아" not in shown
