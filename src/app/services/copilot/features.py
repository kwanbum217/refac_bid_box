"""AI 입찰 코파일럿 기능 등록표.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 9.3.

기능 키, 도입 단계, 현재 tier, 4단계 tier(안), 차감 단위를 이 파일 한 곳에
둡니다. 화면·API·이용권이 모두 이 표를 읽으므로 다른 모듈에 tier 를
하드코딩하지 않습니다.

| 기능 키 | 단계 | 1·2단계 tier | 4단계 tier(안) | 차감 단위 |
| --- | --- | --- | --- | --- |
| `summary` | 1 | free | free | 1 |
| `chips` | 1 | free | free | 1 |
| `card_qualification` | 1 | free | free | 1 |
| `card_market` | 1 | free | 요약 free, 상세 paid | 1 |
| `card_risk` | 3 | free(시범) | paid | 1 |
| `deep_report` | 2 | free(한도만 기록) | paid | 1 |

`card_market` 의 4단계 tier 는 요약과 상세가 갈리므로
`summary_free_detail_paid` 문자열로 표시합니다. `card_risk` 와 `deep_report`
는 4단계에서 `paid` 로 전환하는 안입니다.
"""

from __future__ import annotations

from dataclasses import dataclass

TIER_FREE = "free"
TIER_PAID = "paid"
TIER_SUMMARY_FREE_DETAIL_PAID = "summary_free_detail_paid"


@dataclass(frozen=True)
class FeatureSpec:
    """기능 1건의 등록 정보.

    `tier_now` 는 1·2단계 기준 tier 이고, `tier_stage4` 는 4단계 전환안입니다.
    `units` 는 유료 기능 1회 열람의 차감 단위입니다.
    """

    key: str
    stage: int
    tier_now: str
    tier_stage4: str
    units: int = 1


FEATURES: dict[str, FeatureSpec] = {
    "summary": FeatureSpec("summary", 1, TIER_FREE, TIER_FREE),
    "chips": FeatureSpec("chips", 1, TIER_FREE, TIER_FREE),
    "card_qualification": FeatureSpec("card_qualification", 1, TIER_FREE, TIER_FREE),
    "card_market": FeatureSpec("card_market", 1, TIER_FREE, TIER_SUMMARY_FREE_DETAIL_PAID),
    "card_risk": FeatureSpec("card_risk", 3, TIER_FREE, TIER_PAID),
    "deep_report": FeatureSpec("deep_report", 2, TIER_FREE, TIER_PAID),
}


def get_feature(key: str) -> FeatureSpec:
    """기능 키로 등록 정보를 찾습니다. 없는 키는 KeyError 입니다."""
    return FEATURES[key]
