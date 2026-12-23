"""수기심사 고정 공고 상세 화면 문구 결함 시험.

정본: .orca/capsules/task_manual_eval_pin_ui_text_20261208/capsule.yaml.
원 낙찰방법이 수기심사(낙030001)이고 첨부 판정이 규칙 키를 고정한 공고의 상세
화면에서 확인된 문구 결함 네 가지를 고정합니다.

- 결함 1: 수기심사 고정 공고에 '원 낙찰방법은 적격심사가 아니지만' 안내가 나온다.
- 결함 2: 고정에 성공한 결과에도 '후보 별표:' 경고가 남는다.
- 결함 3: 회원 정량점수로 통과가 불가능한 경우도 '계산 미지원' 배지로 보인다.
- 결함 4: 시·도 기준(rule_key SERVC_LOCAL_*)에 기관 총칭 기준명이 표시된다.

계산 결과(차단 여부·하한율·점수)는 바꾸지 않고 표시 문구와 배지만 확인합니다.
새 심볼 import 는 시험 함수 안에서 하여, 기준 코드에서 수집 오류가 아니라 단언
실패가 되게 합니다.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

TEMPLATE_PATH = Path("src/app/templates/bids/detail.html")
MANUAL_STANDARD_NAME = "기관 적격심사 세부기준"
LOCAL_RULE_KEY = "SERVC_LOCAL_GB_20260108_ATTACH_01"
PPS_RULE_KEY = "SERVC_QUAL_POST_20260526_ATTACH_01"
OLD_QUALIFICATION_SENTENCE = (
    "이 공고의 원 낙찰방법은 적격심사가 아니지만, 첨부 원문에 적격심사 정량평가 안내가 "
    "있어 적격심사 공고로 분류했습니다."
)
NEW_MANUAL_EVAL_SENTENCE = (
    "나라장터 낙찰방법은 수기심사(기관 자체 기준)이며, 첨부 원문이 인용한 기준표로 계산합니다."
)


def _manual_raw() -> dict:
    """낙찰방법명과 코드가 수기심사(낙030001)인 공고의 raw_data 입니다."""
    return {
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidMthdCd": "낙030001",
        "srvceDivNm": "일반용역",
        "sucsfbidLwltRate": "87.745",
        "presmptPrce": "400000000",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
    }


def _non_qualification_raw() -> dict:
    """제한적최저가(낙030022) 공고가 첨부 판정으로 재분류된 경우의 raw_data 입니다."""
    raw = _manual_raw()
    raw["sucsfbidMthdNm"] = "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)"
    raw["sucsfbidMthdCd"] = "낙030022"
    return raw


@pytest.fixture
def detail_bids(isolated_db, monkeypatch):
    """수기심사 고정 공고와 비적격 재분류 고정 공고를 심고 id 를 돌려줍니다."""
    from src.app.core.config import settings
    from src.app.core.timeutil import utcnow
    from src.app.models.bids import BidAnnouncement
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)

    now = utcnow()
    specs = {
        "manual": (_manual_raw(), LOCAL_RULE_KEY, MANUAL_STANDARD_NAME),
        "non_qualification": (
            _non_qualification_raw(),
            PPS_RULE_KEY,
            "조달청 일반용역 적격심사 세부기준",
        ),
    }

    ids: dict[str, int] = {}
    for index, (key, (raw, rule_key, standard_name)) in enumerate(specs.items(), start=1):
        bid = BidAnnouncement(
            bid_ntce_no=f"R26UI20261208{index:03d}",
            bid_ntce_ord="000",
            bid_ntce_nm=f"수기심사 화면 문구 시험 공고 {key}",
            dminstt_nm="경상북도 경북도서관",
            ntce_instt_nm="경상북도",
            category="Servc",
            base_amount=400_000_000,
            presmpt_prce=400_000_000,
            bid_ntce_dt=now,
            bid_clse_dt=now,
            collected_at=now,
            raw_data=raw,
        )
        isolated_db.add(bid)
        isolated_db.flush()
        ids[key] = bid.id
        isolated_db.add(
            NoticeMethodReclassification(
                bid_ntce_no=bid.bid_ntce_no,
                bid_ntce_ord=bid.bid_ntce_ord,
                category=bid.category,
                source_method_code=raw["sucsfbidMthdCd"],
                verdict="qualification",
                standard_name=standard_name,
                standard_issuer=None,
                standard_ref="별표 1",
                rule_key=rule_key,
                location="p.3",
                quote="정량평가 배점 합계가 85점 이상이면 적격으로 본다.",
                rule_version=RULE_VERSION,
                judged_at=now,
            )
        )

    isolated_db.commit()
    return ids


@pytest.fixture
def auth_client(isolated_db):
    """로그인 쿠키를 가진 상세 렌더용 시험 클라이언트."""
    from fastapi.testclient import TestClient

    from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
    from src.app.core.timeutil import utcnow
    from src.app.main import app
    from src.app.models.accounts import CustomUser

    user = CustomUser(
        username="manual_eval_pin_ui_tester",
        password=make_password("pw-test-1234"),
        email="manual-eval-pin-ui@example.com",
        nickname="수기심사 화면 문구",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


# --------------------------------------------------------------------------- #
# 결함 1: 수기심사 고정 공고의 안내 문구
# --------------------------------------------------------------------------- #


def test_pinned_manual_notice_uses_manual_eval_wording(detail_bids, auth_client):
    """수기심사는 원래 적격심사 계열이므로 '적격심사가 아니다' 안내를 쓰지 않는다."""
    body = auth_client.get(f"/bids/{detail_bids['manual']}/").text

    assert NEW_MANUAL_EVAL_SENTENCE in body
    assert OLD_QUALIFICATION_SENTENCE not in body


def test_pinned_non_qualification_notice_keeps_existing_wording(detail_bids, auth_client):
    """제한적최저가 등 비적격 방법에서 재분류된 고정 공고는 기존 문구를 유지한다."""
    body = auth_client.get(f"/bids/{detail_bids['non_qualification']}/").text

    assert OLD_QUALIFICATION_SENTENCE in body
    assert "공고일 판 별표로 계산합니다." in body
    assert NEW_MANUAL_EVAL_SENTENCE not in body


# --------------------------------------------------------------------------- #
# 결함 2: 고정 성공 결과의 후보 별표 경고
# --------------------------------------------------------------------------- #


def _local_pinned_inputs() -> tuple[dict, dict]:
    """시·도 후보가 갈리지만 조달청 별표로 고정되는 공고의 입력입니다."""
    raw = _manual_raw()
    raw.update(
        {
            "bidNtceDt": "2026-07-10 11:30:45",
            "ntceInsttNm": "경기도",
            "dminsttNm": "경기도",
            "sucsfbidLwltRate": "89.995",
        }
    )
    kwargs = {
        "institution_regime": "LOCAL",
        "region_code": "41",
        "region_name": "경기도",
        "method_reclass": SimpleNamespace(verdict="qualification", rule_key=PPS_RULE_KEY),
    }
    return raw, kwargs


def test_pinned_result_hides_candidate_annex_warnings(monkeypatch):
    """고정 규칙으로 계산이 확정되면 후보 별표 경고를 결과에 남기지 않는다."""
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True)
    raw, kwargs = _local_pinned_inputs()

    result = resolve_evaluation_rule_from_raw_data("Servc", raw, **kwargs)

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == PPS_RULE_KEY
    assert result.effective_lwlt_rate == Decimal("89.995")
    assert not [warning for warning in result.warnings if warning.startswith("후보 별표:")]
    assert not [warning for warning in result.warnings if warning.startswith("추천:")]


def test_unpinned_local_result_keeps_candidate_annex_warnings():
    """고정이 안 된 시·도 판정에서는 후보 별표 경고를 그대로 유지한다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = _manual_raw()
    raw.update(
        {
            "sucsfbidMthdNm": "적격심사제",
            "sucsfbidLwltRate": "87.745",
            "bidNtceDt": "2026-07-10 11:30:45",
            "ntceInsttNm": "경기도",
            "dminsttNm": "경기도",
        }
    )

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        raw,
        institution_regime="LOCAL",
        region_code="41",
        region_name="경기도",
    )

    assert result.is_blocked is True
    assert result.block_reason_code == "LOCAL_SERVICE_TYPE_UNRESOLVED"
    assert any(warning.startswith("후보 별표:") for warning in result.warnings)


# --------------------------------------------------------------------------- #
# 결함 3: 회원 점수로 통과 불가한 경우의 배지
# --------------------------------------------------------------------------- #


def _function_source(template: str, name: str) -> str:
    start = template.index(f"function {name}(")
    depth = 0
    for index in range(template.index("{", start), len(template)):
        if template[index] == "{":
            depth += 1
        elif template[index] == "}":
            depth -= 1
            if depth == 0:
                return template[start : index + 1]
    raise AssertionError(f"{name} 의 끝을 찾지 못했습니다")


def _badge_source(template: str) -> str:
    start = template.index("const scopeBadgeInputCodes")
    end = template.index("function renderNegotiation", start)
    helpers = [
        _function_source(template, name)
        for name in ("blockedCodeOf", "getBlockedReasonText", "hasMemberQuantData")
    ]
    return "\n".join(helpers) + "\n" + template[start:end]


def test_badge_marks_member_score_cannot_pass():
    """PRICE_BOUNDS_UNRESOLVED 라도 회원 점수로 통과 불가면 계산 완료로 구분한다."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 를 사용할 수 없습니다")
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    data = {
        "blocked": True,
        "blocked_reason": "PRICE_BOUNDS_UNRESOLVED: 필요 가격점수가 배점한도를 넘습니다.",
        "non_price_score": 12.5,
        "member_bid": {"status": "impossible"},
    }
    script = f"""
const badge = {{ classes: new Set(['badge', 'badge-gray']), text: '', title: '' }};
const handle = {{
  removeClass(names) {{ names.split(' ').forEach(n => badge.classes.delete(n)); return handle; }},
  addClass(name) {{ badge.classes.add(name); return handle; }},
  text(value) {{ badge.text = value; return handle; }},
  attr(name, value) {{ badge[name] = value; return handle; }},
}};
const $ = () => handle;
{_badge_source(template)}
setEvaluationScopeBadge({json.dumps(data, ensure_ascii=False)});
process.stdout.write(JSON.stringify({{
  tones: [...badge.classes].filter(n => n.startsWith('badge-')).join(' '),
  text: badge.text,
}}));
"""
    result = subprocess.run(  # noqa: S603 - node 경로와 인자를 이 테스트가 직접 고정합니다
        [node, "-e", script], capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 0, result.stderr
    rendered = json.loads(result.stdout)
    assert rendered["tones"] == "badge-amber"
    assert rendered["text"] == "계산 완료 · 회원 점수로 통과 불가"


# --------------------------------------------------------------------------- #
# 결함 4: 시·도 기준 이름 표시
# --------------------------------------------------------------------------- #


def test_pinned_local_rule_shows_registry_standard_name(detail_bids, auth_client):
    """rule_key 가 시·도 별표를 가리키면 그 레지스트리 기준 이름을 보여 준다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    rule = next(rule for rule in LOCAL_RULES if rule.rule_id == LOCAL_RULE_KEY)
    body = auth_client.get(f"/bids/{detail_bids['manual']}/").text

    assert rule.table_name in body
    assert MANUAL_STANDARD_NAME not in body
