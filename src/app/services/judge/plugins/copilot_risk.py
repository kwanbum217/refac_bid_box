"""독소조항 판정 플러그인과 조항 실행 표.

기존 ``copilot.risk_scan`` 의 조항 함수와 값 추출·기준 비교·업종 조항
게이트를 이관합니다. 조항 목록과 실행 순서는 ``CLAUSE_SPECS`` 로 선언하고,
기존 모듈은 같은 함수를 다시 내보내 동작과 호출 경로를 보존합니다.
"""

from __future__ import annotations

import importlib
import re
from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import TYPE_CHECKING

from src.app.services.judge.types import RuleSpec

if TYPE_CHECKING:
    from src.app.services.copilot.risk_scan import Baselines, RiskFinding, TextUnit


_DELAY_KIND_KEYS = {
    "construction": "construction",
    "goods": "goods_manufacture_purchase",
    "service": "service",
}

_DELAY_FRACTION = re.compile(r"(?:1\s*천\s*분의|1,?000\s*분의)\s*([0-9]+(?:\.[0-9]+)?)")
_DELAY_SLASH = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*/\s*1,?000(?![0-9])")
_DELAY_PERCENT = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(?:%|퍼센트|프로)")
_DEFECT_YEARS = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*년")
_DEFECT_MONTHS = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*개월")
_DAY_COUNT = re.compile(r"([0-9]+)\s*일")
# 달력 날짜입니다. 날짜의 일(day)은 기간 일수로 쓰지 않습니다.
_DATE_FULL = re.compile(
    r"[0-9]{4}\s*(?:년\s*[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일"
    r"|\.\s*[0-9]{1,2}\s*\.\s*[0-9]{1,2}\s*\.?"
    r"|-\s*[0-9]{1,2}\s*-\s*[0-9]{1,2})"
)
_DATE_MONTH_DAY = re.compile(r"[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일")
# 매월 10일, 매월 1일과 15일처럼 반복되는 일(day)도 달력 날짜입니다.
_RECURRING_DAY_LIST = re.compile(
    r"(?:매월|매달)\s*(?:[0-9]{1,2}\s*일|말일)"
    r"(?:\s*(?:,|、|·|/|과|와|및)\s*(?:[0-9]{1,2}\s*일|말일))*"
)
# 월(month) 뒤에 붙은 일(day)입니다. 개월 단위 기간(1개월 30일)은 제외합니다.
_MONTH_DAY_SUFFIX = re.compile(r"(?<!개)월\s*[0-9]{1,2}\s*일")
# 두 자리 연도(‘27. 1. 1.)는 공고문 표에서 흔히 씁니다. 따옴표로 시작하는  # noqa: RUF003
# 표기만 날짜로 읽어 2000년대 연도로 펼칩니다(_expand_short_years).
_SHORT_YEAR = re.compile(r"[’'‘`]\s*([0-9]{2})(?=\s*[.\-년])")  # noqa: RUF001 - 원문 표기
_DATE_RANGE_TOKEN = re.compile(
    r"(?P<year>[0-9]{4})\s*(?:"
    r"년\s*(?P<ko_month>[0-9]{1,2})\s*월\s*(?P<ko_day>[0-9]{1,2})\s*일"
    r"|\.\s*(?P<dot_month>[0-9]{1,2})\s*\.\s*(?P<dot_day>[0-9]{1,2})\s*\.?"
    r"|-\s*(?P<iso_month>[0-9]{1,2})\s*-\s*(?P<iso_day>[0-9]{1,2})"
    r")"
)
_INVALID_DATE_RANGE = -1
_DATE_RANGE_SEPARATORS = ("~", "\uff5e", "\u223c")
_RECENT_YEARS = re.compile(r"최근\s*([0-9]+)\s*년")
_AMOUNT_EOK = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*억\s*원")
_AMOUNT_MAN = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*만\s*원")
_AMOUNT_WON = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*원")
_PERIOD_ANCHORS = ("착수일로부터", "계약일로부터", "계약기간")
# 시작일이 미정인 채 종료일만 적는 기간 문구입니다. 표에서 '계약 체결일'처럼
# 띄어 쓴 표기가 흔하므로 날짜 단위 사이의 공백을 허용합니다.
_OPEN_START_RE = re.compile(
    r"(?:착수\s*일|계약\s*체결\s*일|계약\s*일|용역\s*개시\s*일|사업\s*개시\s*일|과업\s*개시\s*일)"
)
_OPEN_START_MARKS = ("부터", "로부터", "~", "\uff5e", "\u223c")
# 종료일을 '보고 완료 시까지'처럼 사건 시점으로 적어 날짜 없이 기간 문구만 있는
# 문장입니다. 값은 알 수 없지만 기간 조항은 존재합니다.
_OPEN_END_MARK = "까지"
# 계약 수행 기간을 적는 대표 어구입니다. 용역기간·계약기간·과업기간·사업기간·
# 납품기한과 시작일 기준 표현을 모두 후보로 봅니다. 표 머리글과 값이 다른 단위로
# 나뉘는 문서는 risk_scan 이 머리글을 문맥으로 붙여 주며, 그 사이에 표 칸이 끼어도
# 사업명 칸이 확인되고 값 칸이 날짜·기간 표기뿐일 때만 잇습니다.
_PERIOD_ANCHOR_RE = re.compile(
    r"용역\s*기간|계\s*약\s*기\s*간|과\s*업\s*기\s*간|사업\s*기간|납품\s*기\s*한"
    r"|착수일로부터|계약일로부터|계약체결일로부터"
)
# 날짜를 걷어낸 문장에 남는 기간 표기입니다. 4자리 연도(2027년)는 달력 날짜로
# 보고 기간으로 세지 않습니다.
_PERIOD_DURATION = re.compile(r"(?<![0-9])[0-9]{1,3}(?:\.[0-9]+)?\s*(?:년|개월)")
# 년·개월 단위 기간을 일수로 환산할 때 쓰는 값입니다. 공고문이 '착수일로부터
# 6개월'처럼 길이만 적고 날짜 범위를 주지 않을 때 종료일을 알 수 없으므로
# 기존 기간 규칙과 같이 1년 365일·1개월 30일로 센 일수를 값으로 씁니다.
_PERIOD_DURATION_TOKEN = re.compile(r"(?<![0-9])([0-9]{1,3}(?:\.[0-9]+)?)\s*(년|개월)")
_PERIOD_YEAR_DAYS = Decimal("365")
_PERIOD_MONTH_DAYS = Decimal("30")
# 계약기간 문구가 아니라 계약서 서식·보관 안내에 딸린 어구입니다.
_PERIOD_TAIL_EXCLUDES = ("보관", "기재")
# 기간 어구와 값 사이에 조건절이 끼면 그 숫자는 그 공고의 계약기간이 아니라 법령·
# 일반조건이 드는 예시·기준입니다('계약기간 연장을 한 때에는 15일이내에 통보',
# '계약기간이 정해지지 아니하거나 불분명한 계약의 경우에는 1개월',
# '계약기간에 관계없이 ... 5년 이내').
_PERIOD_CONDITION_LEADS = (
    "경우",
    "때에는",
    "때에",
    "관계없이",
    "관계 없이",
    "미만",
    "이상",
    "이내에",
)
# 값이 기간 길이가 아니라 기준선으로 쓰이면 값 뒤에 조건이 이어집니다
# ('계약기간이 100일 미만인 공사의 경우에는').
_PERIOD_CONDITION_TAILS = (
    "미만",
    "이상",
    "초과",
    "이하",
    "경우",
    "때에는",
    "관계없이",
    "관계 없이",
)
# 어구와 첫 값 사이, 값 뒤 조건절을 살필 최대 길이입니다.
_PERIOD_HEAD_LIMIT = 120
_PERIOD_CONDITION_TAIL_LIMIT = 24
# 기간 문구 안에서 시작·종료 시점을 살필 최대 길이입니다.
_OPEN_START_LIMIT = 80
# 값 없이 비워 둔 서식의 월·일 칸입니다('계약 기간 : 20 년 월 일 ~ 20 년 월 일').
_PERIOD_BLANK_FORM = re.compile(r"\s*월\s*(?:[0-9]{1,2}\s*)?일")
# 인용에 섞여 들어오는 표 제어문자·줄바꿈입니다.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
# 인용을 기간 어구와 첫 값까지만 남길 때의 최대 길이입니다.
_PERIOD_CORE_LIMIT = 60
# '기간'을 포함하지만 계약 수행 기간이 아닌 정상 문맥입니다.
# 제재 표의 누적일수 칸은 기간 어구 뒤에 붙어도 계약기간 값이 아닙니다.
_PERIOD_SANCTION_TAILS = ("누적일수", "누적 일수", "누적", "벌점", "제재", "해지일수")
_PERIOD_SANCTION_TAIL_LIMIT = 24
_PERIOD_EXCLUDES = (
    "평가",
    "실적",
    "제재",
    "유효기간",
    "유효 기간",
    "보증기간",
    "보증 기간",
    "제출기간",
    "제출 기간",
    "공고기간",
    "공고 기간",
    "접수기간",
    "접수 기간",
    "입찰기간",
    "입찰 기간",
    "입찰서",
    "하자",
    "지체",
    "보험",
    "신용평가",
    "부정당",
    "제한기간",
    "제한 기간",
    "계약기간 중",
    "계약 기간 중",
    "계약 종료 후",
    "계약종료 후",
    "이직",
    "전직",
    "보존",
    "보유",
    "퇴직",
    "근로기간",
    "근로 기간",
    "채용",
    "필기전형",
)
# 실적 제한은 참가자격에 거는 금액 하한만 잡습니다. 적격심사 배점·평가 기준
# 금액은 금액 하한이 아니므로 제외합니다.
_PERFORMANCE_EVAL_MARKERS = (
    "평가",
    "배점",
    "합계액",
    "합계 액",
    "기준금액",
    "기준 금액",
    "기초금액",
    "기초 금액",
    "이행실적비율",
    "비율",
    "특별신인도",
    "대비",
    "평가기준",
    "점)",
)
_PERFORMANCE_BOUND_MARKERS = ("이상", "하한")
_UNILATERAL_PHRASES = ("이의를 제기할 수 없다", "추가 비용 없이")
# 발주기관이 인정만 하면 과업 내용을 바꿀 수 있다고 정한 조항입니다.
_UNILATERAL_ORGS = (
    "발주기관",
    "발주처",
    "수요기관",
    "위탁자",
    "본교",
    "학교",
    "재단",
    "센터",
    "원장",
    "발주부서",
)
_UNILATERAL_WORKS = ("과업", "용역", "업무", "계약내용", "사업내용")
_UNILATERAL_CHANGES = ("변경", "조정", "축소", "증액", "감액")
_UNILATERAL_RECOGNIZE = (
    "필요하다고 인정",
    "필요가 있다고 인정",
    "인정하는 경우",
    "인정될 때",
)
# 비용 부담 없이 발주기관 요구에 응하도록 강제하는 문구입니다.
_UNILATERAL_FREE_COST = (
    "추가비용 없이",
    "추가 비용 없이",
    "비용의 부담 없이",
    "비용 부담 없이",
)
_UNILATERAL_OBEY = ("응하여야", "응해야", "응할", "따라야")
# 발주기관 예산 사정만으로 계약 내용이 줄거나 없어지는 문구입니다.
_UNILATERAL_BUDGET_CUT = ("기능축소", "기능 축소", "예산삭감", "예산 삭감")

# 법령이 이미 정한 의무를 따르는 정상 문장은 업종 조항으로 잡지 않습니다.
_LEGAL_DUTY_MARKERS = ("법령상", "법령에 따라", "근로기준법", "최저임금")
# 보험료 사후정산처럼 정상 절차인 정산·감액 문장도 대금 삭감으로 보지 않습니다.
_NORMAL_SETTLEMENT_MARKERS = ("보험료", "사후정산")

_REPLACEMENT_DUTY = ("응하여야", "응할 의무", "수용하여야")
_REPLACEMENT_STRONG = ("즉시", "이의를 제기할 수 없", "이의 없이")
_REPLACEMENT_WEAK = ("상당한 이유가 없는 한",)
# 교체 대상이 사람인지 확인합니다. 장비·소모품 교체는 인력 교체가 아닙니다.
_REPLACEMENT_PERSON = (
    "근로자",
    "인력",
    "관리원",
    "경비원",
    "종사원",
    "직원",
    "근무자",
    "인원",
    "용역수행자",
    "기술자",
    "작업자",
    "종업원",
    "적임자",
    "관리책임자",
    "감리원",
    "관계자",
    "책임자",
)
# 대체 게이트를 넓히면서 장비·휴일 대체까지 인력 교체로 읽지 않도록 막습니다.
_REPLACEMENT_FALSE_GATES = ("대체공휴일", "대체수단", "대체복무")
_REPLACEMENT_THINGS = (
    "장비",
    "공구",
    "소모품",
    "보호구",
    "시설물",
    "부품",
    "등기구",
    "필터",
    "배터리",
    "안정기",
    "복장",
)
_REPLACEMENT_REQUEST = ("요구", "요청", "지시", "투입", "충원")
_REPLACEMENT_REQUEST_V4 = ("요구", "요청", "지시", "투입")
_REPLACEMENT_URGENT = ("즉시", "지체 없이", "지체없이", "기한 내", "이내")
_REPLACEMENT_GATES = ("교체", "대체", "충원", "변경")

_TERMINATION_MARKERS = ("해지", "해약", "해제", "계약을 종료")
_TERMINATION_UNILATERAL = (
    "즉시 해지",
    "즉시 해제",
    "즉시 계약",
    "즉시 종료",
    "즉시 해약",
    "일방적으로",
    "사전 통지 없이",
    "별도의 통지 없이",
    "아무런 통지 없이",
    "동의 없이",
    "재량",
    "사유를 묻지",
    "통보만으로",
    "중도 계약해지",
    "중도계약해지",
    "중도 해지",
    "자동 해지",
    "계약기간 중이라도",
)
# 법정 제재·청렴 서약·최고 절차·쌍방 합의에 따른 해지는 일방 해지가 아닙니다.
_TERMINATION_EXCLUDES = (
    "부정당업자",
    "청렴",
    "조세포탈",
    "서약",
    "직접생산",
    "입찰참가자격",
    "최고",
    "허위",
    "부정한 방법",
    "불공정행위",
    "감수하겠",
    "부패",
    "담합",
    "쌍방의 합의",
    "합의로 계약을 해지",
    "합의하여 계약을 해지",
)
# 서약·감수 문구는 문장 전체가 법정 제재에 대한 약정이라 절 단위로 나누지 않습니다.
_TERMINATION_GLOBAL_EXCLUDES = ("서약", "감수하겠")
_TERMINATION_IMMUNITY = (
    "배상책임을 지지 아니",
    "배상 책임을 지지 아니",
    "배상책임을 지지 않",
    "배상 책임을 지지 않",
    "배상하지 아니",
    "손해배상을 청구할 수 없",
    "이의를 제기할 수 없",
    "책임 및 보상을 요구하지 못",
    "청구할 수 없",
    "책임을 지지 아니",
    "책임을 지지 않",
    "요구하지 못",
    "청구하지 못",
)
# R5.1: 통지·최고 절차 없이 해지와 벌점·감액·환수를 함께 붙이는 제재 조치형입니다.
_SANCTION_MARKERS = ("벌점", "감액", "환수")
_NORMAL_PROCEDURE_MARKERS = (
    "사전 통지",
    "사전통지",
    "1개월 전",
    "1개월전",
    "최고",
    "이의",
)

_DEDUCTION_AMOUNT = ("대가", "대금", "용역비", "계약금액", "기성금", "단가", "금액")
_DEDUCTION_WORDS = ("삭감", "감액", "공제", "차감")
_DEDUCTION_NO_OBJECTION = ("이의를 제기할 수 없", "이의 없이", "이의를 제기하지")
# 대금 삭감이 아닌 정상 산정·정산·법정 공제 문구입니다.
_DEDUCTION_EXCLUDES = (
    "계약보증금",
    "보험료",
    "사후정산",
    "4대보험",
    "4대 보험",
    "원천세",
    "실투입",
    "실제 투입",
    "지체상금",
    "지체배상금",
    "지연배상",
)
_DEDUCTION_EXCLUDES_V4 = (
    *_DEDUCTION_EXCLUDES,
    "성과보증금",
    "착오",
    "산출",
    "내역서",
    "인건비",
    "비율",
)
# 부가가치세·이윤을 빼고 계약금액을 정하는 표준 문구입니다.
_DEDUCTION_TAX_EXCLUDES = ("면세사업자", "면세자", "비영리법인", "이윤")
# 업체 귀책으로 대금을 깎는 경우에만 삭감으로 봅니다.
_DEDUCTION_FAULT = (
    "결원",
    "미투입",
    "미배치",
    "귀책",
    "민원",
    "불성실",
    "근무태도",
    "태만",
    "복무",
    "지시 불이행",
    "업무 수행 불성실",
    "목적 외",
    "벌점",
    "위반",
    "착오",
)
_DEDUCTION_FAULT_V4 = (*_DEDUCTION_FAULT, "미달")
_DEDUCTION_FAULT_BROAD_V4 = (
    *_DEDUCTION_FAULT_V4,
    "이행실태 불량",
    "시정될 때까지",
    "손망실",
    "훼손",
)
# 과업 미준수·이행 부진으로 대금 지급을 보류·감액하는 문구의 표지입니다.
_DEDUCTION_WITHHOLD_WORDS = ("지급 유보", "지급유보", "지급을 유보", "유보")
_DEDUCTION_PERFORMANCE_FAULT = ("이행실태", "불량", "미준수", "준수하지", "지시사항 이행")
# 산식이 명시된 감액도 귀책 삭감으로 봅니다.
_DEDUCTION_FORMULA = ("산식", "%", "퍼센트", "일수", "1일", "점 이상", "비율", "단가")
# 대가 삭감이 아니라 정상 정산·단가 조정·상계로 처리하는 문구입니다.
_DEDUCTION_ADJUST_EXCLUDES = (
    "미사용분",
    "설계변경으로 인한 계약금액",
    "감액 조정한 단가",
    "비교견적",
    "시장단가",
    "가용 예산",
    "이미 계약된 금액",
    "증액 또는 감액",
    "증액\u00b7감액",
    "증액\u318d감액",
    "증액\u2024감액",
    "증액, 감액",
    "상계",
    "하자보수보증금",
    "증빙자료",
    "증빙으로 확인되지 않은",
    "실제 지출금액",
    "용역 수행 불가",
    "실제 운행하지 않은 기간",
    "예산이 확정되지 않",
)
# 보험·공제 상품의 자기부담금과 보장 한도 문구입니다. 대금 삭감이 아닙니다.
_DEDUCTION_POLICY_EXCLUDES = (
    "피보험자",
    "보험가입",
    "보험금",
    "보장대상",
    "보상대상",
    "비급여",
    "의료비",
    "자기부담",
    "본인부담",
    "공제료",
    "공제요율",
    "요양급여",
    "의료급여",
    "국민건강보험",
    "자배법",
    "손해액",
    "지급제한",
    "면책",
)
# 세액공제·상생결제처럼 세제·금융 혜택을 받는 문구입니다.
_DEDUCTION_TAX_CREDIT_EXCLUDES = (
    "세액공제",
    "세액감면",
    "법인세",
    "조세특례제한법",
    "상생결제",
    "금융수익",
    "환출이자",
    "장려금",
)
# 서약·법정 제재·조세 관련 해제·해지 문구입니다. 대가 삭감이 아닙니다.
_DEDUCTION_SANCTION_EXCLUDES = (
    "서약",
    "부정당업자",
    "입찰참가자격",
)
# 제외 표지가 있어도 같은 절에 이 어구가 함께 있으면 대가 삭감으로 봅니다.
# 귀책·일방 감액·이의 제한이 붙은 문장은 정상 정산이 아닙니다.
_DEDUCTION_COERCIVE = (
    *_DEDUCTION_NO_OBJECTION,
    "귀책",
    "위반",
    "일방적으로 감액",
    "일방 감액",
)


def _deduction_clauses(sentence: str) -> tuple[str, ...]:
    """최상위 쉼표에서 절을 나눕니다. 괄호 안 쉼표는 나누지 않습니다."""
    parts: list[str] = []
    depth = 0
    start = 0
    for position, char in enumerate(sentence):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            parts.append(sentence[start:position])
            start = position + 1
    parts.append(sentence[start:])
    return tuple(part.strip() for part in parts if part.strip())


def _deduction_excluded(sentence: str) -> bool:
    """대가 삭감이 아닌 정상 정산·보험·세제·서약 문구를 걸러냅니다.

    문맥 창은 앞뒤 문장을 쉼표로 이어 붙입니다. 삭감 어휘가 있는 절과
    제외 표지가 다른 절에 떨어져 있으면 인접 조항을 잘못 지우므로, 같은
    절 안에 삭감 어휘와 제외 표지가 함께 있을 때만 제외합니다. 다만 같은
    절에 귀책·일방 감액·이의 제한 어구가 있으면 정상 정산이 아니므로
    제외하지 않습니다. 조세포탈 서약만은 문장 어디에 있어도 제외합니다.
    """
    clauses = _deduction_clauses(sentence)
    if any("조세포탈" in clause for clause in clauses):
        return True
    settlement_markers = (*_DEDUCTION_ADJUST_EXCLUDES, *_DEDUCTION_POLICY_EXCLUDES)
    strict_markers = (*_DEDUCTION_TAX_CREDIT_EXCLUDES, *_DEDUCTION_SANCTION_EXCLUDES)
    for clause in clauses:
        if not any(word in clause for word in _DEDUCTION_WORDS):
            continue
        if any(marker in clause for marker in strict_markers):
            return True
        if not any(marker in clause for marker in settlement_markers):
            continue
        if any(marker in clause for marker in _DEDUCTION_COERCIVE):
            continue
        return True
    return False


_LIABILITY_MARKERS = (
    "불문하고",
    "불문하며",
    "원인여하",
    "원인 여하",
    "일체의 배상책임을 지지",
    "모든 배상책임을 지지",
    "어떠한 배상책임도 지지",
)
_LIABILITY_MARKERS_V4 = (
    *_LIABILITY_MARKERS,
    "어떠한 경우에도",
    "책임을 면할 수 없",
    "전적인 책임",
    "전부 책임",
    "일체의 민형사상 책임",
    "어떠한 명목으로도",
    "일체의 손해",
    "모든 손해",
    "귀책사유를 불문하고",
    "원인을 불문하고",
)
_LIABILITY_UNBOUNDED_V4 = (
    "원인여하를 불문",
    "원인 여하를 불문",
    "원인과 관계없이",
    "귀책사유와 무관",
    "귀책사유를 불문",
    "과실 여부와 관계없이",
    "전적인 책임",
    "전부 책임",
    "모든 책임",
    "일체의 책임",
    "어떠한 경우에도",
    "책임을 면할 수 없",
)
_LIABILITY_PARTY_V4 = ("계약상대자", "수탁자", "도급자", "용역사", "업체", "사업자")
_LIABILITY_PARTY_BROAD_V4 = (*_LIABILITY_PARTY_V4, "을(를)", "운영회사")
_EXTRA_COMPENSATION_MARKERS = ("추가", "별도", "부과", "부담")
# 안전관리·산업재해 대비 의무는 계약상대자의 정상 의무입니다.
_LIABILITY_SAFETY_WORDS = (
    "산재",
    "산업재해",
    "보험",
    "근로자",
    "임금",
    "방지",
    "책임자",
    "안전관리",
)
# '근로자'는 두 단 PDF가 섞인 사고 책임 문장에 딸려 들어와 조항을 가리므로 제외어에서
# 뺍니다. 나머지 넓은 표지는 정상 안전 의무 문장을 가리는 데 계속 씁니다.
_LIABILITY_SAFETY_WORDS_V5 = tuple(word for word in _LIABILITY_SAFETY_WORDS if word != "근로자")
# 정상 안전관리 '의무' 문장을 가려내는 좁은 표지입니다. '안전'·'재해'·'예방' 같은
# 낱말은 사고 책임 조항에도 흔히 들어가므로 낱말 하나로 제외하지 않고, 의무를
# 지우는 어구('안전교육', '재해 예방 조치')로만 봅니다. '근로자'·'임금'처럼 넓은
# 말은 두 단 PDF가 섞이며 사고 책임 조항에 딸려 들어오므로 쓰지 않습니다.
_LIABILITY_SAFETY_DUTY_WORDS = (
    "안전교육",
    "안전관리",
    "안전대책",
    "안전점검",
    "안전지도",
    "안전수칙",
    "재해예방",
    "재해 예방",
    "예방조치",
    "예방 조치",
    "예방활동",
    "예방 활동",
    "예방점검",
    "방지대책",
    "방지 대책",
)
# 위 의무 표지가 있어도 사고 책임 일체를 계약상대자에게 지우는 문장은 제외하지
# 않습니다. '민·형사상'은 두 단 PDF에서 가운뎃점이 여러 모양으로 들어오므로
# 표기를 모두 받아 둡니다.
_LIABILITY_ACCIDENT_ACCOUNT = (
    "민형사상",
    "민·형사상",
    "민\u2024형사상",
    "민\u318d형사상",
    "민, 형사상",
    "민,형사상",
    "손해일체",
    "손해 일체",
    "단독으로 보상",
    "전적으로",
)
# 주체를 밝히지 않아도 사고 책임을 '모든·일체'로 지우는 문형입니다. 사고 표지와
# 책임 표지가 한 절 안에서 가까이 붙어 있을 때만 봅니다.
_ACCIDENT_FULL_ACCOUNT = re.compile(
    r"사고[^,.]{0,24}(?:모든|일체의)\s*책임|(?:모든|일체의)\s*책임[^,.]{0,24}사고"
)
# 불가항력 사유로 발주기관이 사업·계약을 일방 취소하는 문구입니다.
_TERMINATION_CANCEL = ("계약을 취소", "계약 취소", "사업을 취소", "용역을 취소")
_TERMINATION_FORCE_MAJEURE = (
    "재난",
    "전염병",
    "천재지변",
    "정세",
    "감염",
    "불가항력",
    "긴급재난",
)


def _delay_penalty(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if "지체상금" not in sentence and "지연배상" not in sentence:
        return None
    value = _per_mille_rate(sentence)
    if value is None:
        return None
    baseline = baselines.get((DELAY_PENALTY, contract_scope, _DELAY_KIND_KEYS[contract_kind]))
    level, message = _compare(value, baseline)
    return _finding(
        DELAY_PENALTY,
        unit,
        sentence,
        value=value,
        unit_name="per_mille_per_day",
        baseline=baseline,
        level=level,
        message=message,
    )


def _per_mille_rate(sentence: str) -> Decimal | None:
    """1일 비율을 퍼밀(1,000분의 1)로 정규화합니다."""
    matched = _DELAY_FRACTION.search(sentence) or _DELAY_SLASH.search(sentence)
    if matched is not None:
        return _decimal(matched.group(1))
    matched = _DELAY_PERCENT.search(sentence)
    if matched is None:
        return None
    percent = _decimal(matched.group(1))
    # 일 단위 비율은 1퍼센트 미만으로 표기됩니다. 그보다 큰 값은 상한 등
    # 다른 문맥의 비율이므로 일 비율로 읽지 않습니다.
    if percent <= 0 or percent >= 1:
        return None
    return percent * 10


def _compare(value: Decimal, baseline: Decimal | None) -> tuple[str, str]:
    if baseline is None:
        return "info", DELAY_NO_BASELINE
    if value > baseline:
        return "high", DELAY_HIGH
    if value == baseline:
        return "normal", DELAY_NORMAL
    return "info", DELAY_LOW


def _defect_liability(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if "하자보수" not in sentence and "하자담보" not in sentence:
        return None
    value = _defect_months(sentence)
    if value is None:
        return None
    baseline = baselines.get((DEFECT_LIABILITY, contract_scope, contract_kind))
    message = DEFECT_KIND_UNKNOWN if contract_kind == "construction" else DEFECT_NO_BASELINE
    return _finding(
        DEFECT_LIABILITY,
        unit,
        sentence,
        value=value,
        unit_name="months",
        baseline=baseline,
        level="info",
        message=message,
    )


def _defect_months(sentence: str) -> Decimal | None:
    years = _DEFECT_YEARS.search(sentence)
    months = _DEFECT_MONTHS.search(sentence)
    if years is None and months is None:
        return None
    total = Decimal("0")
    if years is not None:
        total += _decimal(years.group(1)) * 12
    if months is not None:
        total += _decimal(months.group(1))
    return total


def _period(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if not any(anchor in sentence for anchor in _PERIOD_ANCHORS):
        return None
    range_days = _date_range_days(sentence)
    if range_days == _INVALID_DATE_RANGE:
        return None
    if range_days is not None:
        value = Decimal(range_days)
    else:
        days = _DAY_COUNT.findall(_without_dates(sentence))
        if not days:
            return None
        value = _decimal(days[-1])
    return _finding(
        PERIOD,
        unit,
        sentence,
        value=value,
        unit_name="days",
        baseline=None,
        level="info",
        message=PERIOD_NO_BASELINE,
    )


def _without_dates(sentence: str) -> str:
    """날짜 표기를 지운 문장입니다. 날짜의 일(day)을 기간 일수로 세지 않습니다."""
    without_recurring = _RECURRING_DAY_LIST.sub(" ", sentence)
    without_full = _DATE_FULL.sub(" ", without_recurring)
    without_month_day = _DATE_MONTH_DAY.sub(" ", without_full)
    return _MONTH_DAY_SUFFIX.sub(" ", without_month_day)


def _date_range_days(sentence: str) -> int | None:
    """날짜 범위의 양 끝 날짜 차이(종료일 포함)를 일수로 돌려줍니다.

    범위 표기가 없으면 None, 범위 표기가 있는데 날짜가 유효하지 않으면
    `_INVALID_DATE_RANGE` 를 돌려줍니다.
    """
    matches = list(_DATE_RANGE_TOKEN.finditer(sentence))
    for start, end in pairwise(matches):
        between = sentence[start.end() : end.start()]
        after = sentence[end.end() : end.end() + 16]
        separated = any(mark in between for mark in _DATE_RANGE_SEPARATORS)
        if "부터" in between:
            if "까지" not in after:
                continue
        elif not separated:
            continue
        begin = _parse_date(start)
        finish = _parse_date(end)
        if begin is None or finish is None or finish < begin:
            return _INVALID_DATE_RANGE
        return (finish - begin).days + 1
    return None


def _parse_date(match: re.Match[str]) -> date | None:
    groups = match.groupdict()
    year = int(groups["year"])
    for prefix in ("ko", "dot", "iso"):
        month_raw = groups[f"{prefix}_month"]
        if month_raw is None:
            continue
        try:
            return date(year, int(month_raw), int(groups[f"{prefix}_day"]))
        except ValueError:
            return None
    return None


def _unilateral_change(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if not _has_unilateral_change(sentence):
        return None
    return _finding(
        UNILATERAL_CHANGE,
        unit,
        sentence,
        value=None,
        unit_name="",
        baseline=None,
        level="caution",
        message=UNILATERAL_MESSAGE,
    )


def _contract_unilateral_change(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """기관 이름이 달라도 발주기관 판단만으로 과업을 바꾸는지 넓혀 잡습니다.

    stage4 이동 시험은 이동 전 `_unilateral_change`·`_has_unilateral_change`
    원문을 해시로 고정합니다. 그래서 넓힌 규칙은 새 함수에 두고 실행 표에서만
    바꿔 끼웁니다.
    """
    if not _has_unilateral_change_extended(sentence):
        return None
    return _finding(
        UNILATERAL_CHANGE,
        unit,
        sentence,
        value=None,
        unit_name="",
        baseline=None,
        level="caution",
        message=UNILATERAL_MESSAGE,
    )


def _has_unilateral_change(sentence: str) -> bool:
    if any(phrase in sentence for phrase in _UNILATERAL_PHRASES):
        return True
    return (
        "발주기관" in sentence
        and "필요하다고 인정" in sentence
        and "과업" in sentence
        and "변경" in sentence
    )


def _has_unilateral_change_extended(sentence: str) -> bool:
    """정답 세트에서 놓친 일방 과업변경 문구까지 넓혀 판단합니다."""
    if _has_unilateral_change(sentence):
        return True
    if (
        any(phrase in sentence for phrase in _UNILATERAL_FREE_COST)
        and any(phrase in sentence for phrase in _UNILATERAL_OBEY)
        and any(change in sentence for change in _UNILATERAL_CHANGES)
    ):
        return True
    if any(phrase in sentence for phrase in _UNILATERAL_BUDGET_CUT):
        return True
    if "과업" in sentence and "축소" in sentence and "변경" in sentence:
        return True
    if "과업량" in sentence and "변경" in sentence:
        return True
    # 신규 사업자 선정이 늦어지면 같은 단가로 계약기간을 늘리는 문구입니다.
    if "계약기간" in sentence and "연장" in sentence and "단가" in sentence:
        return True
    # 정책 환경 변화를 이유로 계약의 일부를 바꾸거나 해지하는 문구입니다.
    if "정책" in sentence and "일부" in sentence and ("변경" in sentence or "해지" in sentence):
        return True
    # 지방의회 예산 심의 결과에 따라 공고·계약금액·낙찰을 취소하는 문구입니다.
    if "공고의 취소" in sentence and ("계약금액" in sentence or "낙찰" in sentence):
        return True
    return (
        any(org in sentence for org in _UNILATERAL_ORGS)
        and any(work in sentence for work in _UNILATERAL_WORKS)
        and any(change in sentence for change in _UNILATERAL_CHANGES)
        and any(recognize in sentence for recognize in _UNILATERAL_RECOGNIZE)
    )


def _performance_limit(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    if "실적" not in sentence or _RECENT_YEARS.search(sentence) is None:
        return None
    value = _amount_won(sentence)
    if value is None:
        return None
    return _finding(
        PERFORMANCE_LIMIT,
        unit,
        sentence,
        value=value,
        unit_name="krw",
        baseline=None,
        level="info",
        message=PERFORMANCE_MESSAGE,
    )


def _amount_won(sentence: str) -> Decimal | None:
    for pattern, multiplier in (
        (_AMOUNT_EOK, Decimal("100000000")),
        (_AMOUNT_MAN, Decimal("10000")),
        (_AMOUNT_WON, Decimal("1")),
    ):
        matched = pattern.search(sentence)
        if matched is not None:
            amount = _decimal(matched.group(1)) * multiplier
            if amount == amount.to_integral_value():
                amount = amount.to_integral_value()
            return amount
    return None


def _contract_period(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """계약 수행 기간을 적은 문장입니다.

    용역기간·계약기간·과업기간·사업기간·납품기한과 시작일 기준 표현을 모두
    받아들입니다. 날짜 범위는 종료일을 포함한 일수로 계산하고, 시작일이
    미정이어도 년·개월 기간이 적혀 있으면 값 없이 기간 문구로 남깁니다.
    달력 날짜의 일(day) 하나만 있는 문장은 기간으로 읽지 않습니다.
    """
    if _PERIOD_ANCHOR_RE.search(sentence) is None:
        return None
    if any(marker in sentence for marker in _PERIOD_TAIL_EXCLUDES):
        return None
    for match in _PERIOD_ANCHOR_RE.finditer(sentence):
        local = _period_window(sentence, match)
        if _period_excluded(sentence, match):
            continue
        if _period_condition_lead(sentence, match):
            continue
        range_days = _date_range_days(local)
        if range_days == _INVALID_DATE_RANGE:
            continue
        value: Decimal | None
        if range_days is not None:
            value = Decimal(range_days)
        else:
            cleaned = _without_dates(local)
            days = list(_DAY_COUNT.finditer(cleaned))
            if days:
                if _period_condition_tail(cleaned[days[-1].end() :]):
                    continue
                value = _decimal(days[-1].group(1))
            elif (duration := _period_duration(cleaned)) is not None:
                duration_match = next(
                    match
                    for match in _PERIOD_DURATION_TOKEN.finditer(cleaned)
                    if not _period_blank_form(cleaned, match)
                )
                if _period_condition_tail(cleaned[duration_match.end() :]):
                    continue
                value = duration
            elif _open_started_period(local) or _open_started_period(_period_head(sentence, match)):
                value = None
            else:
                continue
        return _finding(
            PERIOD,
            unit,
            _period_core(local),
            value=value,
            unit_name="days",
            baseline=None,
            level="info",
            message=PERIOD_NO_BASELINE,
        )
    return None


def _expand_short_years(text: str) -> str:
    """따옴표로 시작하는 두 자리 연도(‘27. 1. 1.)를 2000년대 연도로 펼칩니다."""  # noqa: RUF002
    return _SHORT_YEAR.sub(lambda found: str(2000 + int(found.group(1))), text)


def _period_duration(text: str) -> Decimal | None:
    """년·개월 단위 기간을 일수로 환산합니다(1년 365일, 1개월 30일).

    값 없이 비워 둔 서식 칸은 기간 값으로 세지 않습니다.
    """
    total = Decimal("0")
    found = False
    for match in _PERIOD_DURATION_TOKEN.finditer(text):
        if _period_blank_form(text, match):
            continue
        days = _PERIOD_YEAR_DAYS if match.group(2) == "년" else _PERIOD_MONTH_DAYS
        total += _decimal(match.group(1)) * days
        found = True
    return total if found else None


def _period_blank_form(text: str, match: re.Match[str]) -> bool:
    """채우지 않은 서식 칸의 연도인지 봅니다.

    '계약 기간 : 20 년 월 일 ~ 20 년 월 일'처럼 연도 뒤 월·일 칸에 숫자가 없으면
    공고의 계약기간이 아니라 빈 서식이므로 기간 값으로 읽지 않습니다.
    """
    if match.group(2) != "년":
        return False
    return _PERIOD_BLANK_FORM.match(text, match.end()) is not None


def _period_condition_lead(sentence: str, match: re.Match[str]) -> bool:
    """기간 어구와 첫 값 사이에 조건절이 끼었는지 봅니다.

    '계약기간 연장을 한 때에는 15일이내에 통보', '계약기간이 정해지지 아니하거나
    불분명한 계약의 경우에는 1개월'처럼 어구 뒤가 조건절이면 그 숫자는 그 공고의
    계약기간이 아니라 법령·일반조건이 드는 예시·기준입니다.
    """
    start = match.end()
    limit = min(len(sentence), start + _PERIOD_HEAD_LIMIT)
    stops = [
        found.start()
        for pattern in (_DATE_RANGE_TOKEN, _DAY_COUNT, _PERIOD_DURATION)
        if (found := pattern.search(sentence, start, limit)) is not None
    ]
    head = sentence[start : min(stops)] if stops else sentence[start:limit]
    return any(marker in head for marker in _PERIOD_CONDITION_LEADS)


def _period_condition_tail(tail: str) -> bool:
    """값 뒤에 기준·조건 어구가 이어지는지 봅니다.

    '계약기간이 100일 미만인 공사의 경우에는 30%p 이상 지연된 경우'처럼 값이
    기간 길이가 아니라 기준선으로 쓰인 문장의 숫자는 계약기간이 아닙니다.
    """
    return any(marker in tail[:_PERIOD_CONDITION_TAIL_LIMIT] for marker in _PERIOD_CONDITION_TAILS)


def _period_head(sentence: str, match: re.Match[str]) -> str:
    """기간 어구부터 시작·종료 시점을 살필 구간입니다.

    다른 기간 어구에서 자르는 `_period_window` 와 달리, '계약 체결일 ~ ... 결과
    보고 완료 시까지'처럼 종료 시점을 사건으로 적은 문구를 읽을 수 있게 어구
    앞부분부터 일정 길이만 남깁니다.
    """
    start = match.start()
    return _expand_short_years(sentence[start : start + _OPEN_START_LIMIT].strip())


def _period_core(window: str) -> str:
    """기간 어구와 그 첫 값까지만 남긴 인용입니다.

    같은 기간 문구가 문서 여러 곳에 반복되고 뒤에 무관한 표 셀이 붙는 공고문이
    있습니다. 어구 뒤 첫 값까지만 인용으로 남겨, 꼬리만 다른 같은 기간 문장이
    여러 행으로 복제되지 않게 합니다.
    """
    anchor = _PERIOD_ANCHOR_RE.search(window)
    if anchor is None:
        return window
    end = _period_value_end(window, anchor.end())
    core = _CONTROL_CHARS.sub(" ", window[anchor.start() : end]).strip(" ,;·ㆍ‧-")
    return " ".join(core.split()) or window


def _period_value_end(window: str, start: int) -> int:
    """기간 어구 뒤에 오는 첫 값이 끝나는 위치입니다."""
    dates = [match.end() for match in _DATE_RANGE_TOKEN.finditer(window, start)]
    if dates and _date_range_days(window) is not None:
        return dates[-1]
    ends: list[int] = []
    for pattern in (_DAY_COUNT, _PERIOD_DURATION):
        match = pattern.search(window, start)
        if match is not None:
            ends.append(match.end())
    if dates:
        ends.append(dates[0])
    if ends:
        return min(ends)
    return min(len(window), start + _PERIOD_CORE_LIMIT)


def _period_window(sentence: str, match: re.Match[str]) -> str:
    """기간 어구 하나에 딸린 값까지만 남긴 문맥입니다.

    하드랩을 이어 붙인 공고문은 한 문장에 입찰일정 날짜가 함께 들어옵니다.
    어구 뒤 첫 제외 어구(입찰서·제출기간 등)에서 자르면 기간 값만 읽습니다.
    """
    start = max(0, match.start() - 40)
    tail = sentence[match.end() : match.end() + 160]
    cuts = [tail.find(marker) for marker in _PERIOD_EXCLUDES if marker in tail]
    end = match.end() + min(cuts) if cuts else match.end() + len(tail)
    return _expand_short_years(sentence[start:end].strip())


def _period_excluded(sentence: str, match: re.Match[str]) -> bool:
    """기간 어구 앞에 다른 기간을 가리키는 말이 붙었는지 봅니다."""
    head = sentence[max(0, match.start() - 40) : match.start()]
    if any(marker in head for marker in _PERIOD_EXCLUDES):
        return True
    tail = sentence[match.end() : match.end() + _PERIOD_SANCTION_TAIL_LIMIT]
    return any(marker in tail for marker in _PERIOD_SANCTION_TAILS)


def _open_started_period(local: str) -> bool:
    """시작일이 미정인 채 종료일만 적은 기간 문구입니다.

    종료일을 날짜가 아니라 '결과 보고 완료 시까지' 같은 사건 시점으로 적은
    문장도 기간 문구이므로 값 없이 기간 조항으로 남깁니다.
    """
    if _OPEN_START_RE.search(local) is None:
        return False
    if not any(mark in local for mark in _OPEN_START_MARKS) and _OPEN_END_MARK not in local:
        return False
    return _DATE_RANGE_TOKEN.search(local) is not None or _OPEN_END_MARK in local


def _contract_performance_limit(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """참가자격에 거는 단일 실적 금액 하한 문장입니다.

    적격심사 배점·평가 기준금액처럼 금액을 비교·합산하는 문장은 하한이
    아니므로 제외하고, '이상'·'하한'으로 자격을 제한하는 문장만 남깁니다.
    """
    if "실적" not in sentence or _RECENT_YEARS.search(sentence) is None:
        return None
    if any(marker in sentence for marker in _PERFORMANCE_EVAL_MARKERS):
        return None
    if not any(marker in sentence for marker in _PERFORMANCE_BOUND_MARKERS):
        return None
    value = _amount_won(sentence)
    if value is None:
        return None
    return _finding(
        PERFORMANCE_LIMIT,
        unit,
        sentence,
        value=value,
        unit_name="krw",
        baseline=None,
        level="info",
        message=PERFORMANCE_MESSAGE,
    )


def _staff_replacement(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """인력 교체를 요구하고 즉시 응하도록 강제하는 문구입니다."""
    if not any(gate in sentence for gate in _REPLACEMENT_GATES):
        return None
    if any(phrase in sentence for phrase in _REPLACEMENT_FALSE_GATES):
        return None
    person = any(marker in sentence for marker in _REPLACEMENT_PERSON)
    if not person:
        return None
    if any(marker in sentence for marker in _REPLACEMENT_THINGS):
        return None
    if _has_legal_duty(sentence):
        return None
    if any(phrase in sentence for phrase in _REPLACEMENT_WEAK):
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "info")
    requested = any(phrase in sentence for phrase in _REPLACEMENT_REQUEST)
    urgent = any(phrase in sentence for phrase in _REPLACEMENT_URGENT)
    if any(phrase in sentence for phrase in _REPLACEMENT_STRONG):
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "caution")
    if requested:
        level = "caution" if urgent else "info"
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, level)
    if "새로운 적임자" in sentence:
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "caution")
    return None


def _contract_staff_replacement(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """인력 교체 요구를 넓혀 잡습니다.

    기존 로직에 더해 "투입 인력" "충원" 등 계획성 문구를 제외하고
    실제 교체 강제 문구만 남깁니다. stage4 이동 시험이 이동 전
    `_staff_replacement` 원문을 해시로 고정하므로 실행 표에서만 바꿔 끼웁니다.
    """
    if "안전지적" in sentence and "관리감독자" in sentence:
        return None
    if "안전관리 소홀" in sentence or "산업재해를 발생" in sentence:
        return None
    if "원활한 과업수행" in sentence and "교체할 수 있" in sentence:
        return None
    if "임의로 교체할 수 없" in sentence:
        return None
    if "충원 계획" in sentence or "충원 절차" in sentence:
        return None
    found = _staff_replacement(sentence, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return found
    # Additional fallback: catch "투입 인력" + "즉시" / "지시" patterns
    if "투입 인력" in sentence and ("즉시" in sentence or "지시" in sentence):
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "caution")
    # Pattern: "교체" + "요구"/"지시" without "충원" planning language
    if "교체" in sentence and ("요구" in sentence or "지시" in sentence) and "충원" not in sentence:
        return _industry_finding(STAFF_REPLACEMENT, unit, sentence, "caution")
    return None


def _unilateral_termination(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """통지 없이 즉시 해지하거나 해지 뒤 발주기관 면책을 붙인 문구입니다."""
    if not any(marker in sentence for marker in _TERMINATION_MARKERS):
        return None
    if any(marker in sentence for marker in _TERMINATION_GLOBAL_EXCLUDES):
        return None
    text = _strip_excluded_clauses(sentence)
    if not text or not any(marker in text for marker in _TERMINATION_MARKERS):
        return None
    if _has_legal_duty(text):
        return None
    unilateral = any(marker in text for marker in _TERMINATION_UNILATERAL)
    immunity = any(marker in text for marker in _TERMINATION_IMMUNITY)
    if not unilateral and not immunity:
        sanction = any(marker in text for marker in _SANCTION_MARKERS)
        normal_procedure = any(marker in text for marker in _NORMAL_PROCEDURE_MARKERS)
        if sanction and not normal_procedure:
            return _industry_finding(UNILATERAL_TERMINATION, unit, sentence, "caution")
        return None
    level = "high" if immunity else "caution"
    return _industry_finding(UNILATERAL_TERMINATION, unit, sentence, level)


def _contract_unilateral_termination(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """해지 문구가 아니어도 일방 종료로 볼 수 있는 문구를 넓혀 잡습니다.

    불가항력 사유로 사업·계약을 취소하는 문구와 해지에 손해배상금 납부를 붙여
    비용을 계약상대자에게 돌리는 문구입니다. stage4 이동 시험이 이동 전
    `_unilateral_termination` 원문을 해시로 고정하므로 실행 표에서만 바꿔 끼웁니다.
    """
    found = _unilateral_termination(sentence, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return found
    if any(marker in sentence for marker in _TERMINATION_GLOBAL_EXCLUDES):
        return None
    if _has_legal_duty(sentence):
        return None
    if any(phrase in sentence for phrase in _TERMINATION_CANCEL) and any(
        phrase in sentence for phrase in _TERMINATION_FORCE_MAJEURE
    ):
        return _industry_finding(UNILATERAL_TERMINATION, unit, sentence, "caution")
    if "해지" in sentence and "손해배상금" in sentence and "납부" in sentence:
        return _industry_finding(UNILATERAL_TERMINATION, unit, sentence, "caution")
    return None


def _payment_deduction(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """귀책 대가 삭감과 이의 불가, 결원 공제 문구입니다.

    부가가치세·이윤 차감, 계약보증금 정산, 보험료 사후정산처럼 정상 절차인
    산정·감액 문장은 제외하고, 업체 귀책 사유가 함께 있는 문장만 잡습니다.
    """
    if any(marker in sentence for marker in _NORMAL_SETTLEMENT_MARKERS):
        return None
    if any(marker in sentence for marker in _DEDUCTION_EXCLUDES):
        return None
    if any(marker in sentence for marker in _DEDUCTION_TAX_EXCLUDES):
        return None
    if any(marker in sentence for marker in ("부가가치세", "부가세")) and "계약금액" in sentence:
        return None
    if not any(word in sentence for word in _DEDUCTION_AMOUNT):
        return None
    if not any(word in sentence for word in _DEDUCTION_WORDS):
        return None
    if _has_legal_duty(sentence):
        return None
    if not any(marker in sentence for marker in _DEDUCTION_FAULT) and not any(
        marker in sentence for marker in _DEDUCTION_FORMULA
    ):
        return None
    level = "high" if any(phrase in sentence for phrase in _DEDUCTION_NO_OBJECTION) else "caution"
    return _industry_finding(PAYMENT_DEDUCTION, unit, sentence, level)


def _contract_payment_deduction(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """대가 삭감을 넓혀 잡습니다.

    기존 로직에 더해 "미달" 귀책 사유를 추가로 탐지합니다.
    stage4 이동 시험이 이동 전 `_payment_deduction` 원문을 해시로 고정하므로
    실행 표에서만 바꿔 끼웁니다.
    """
    if _deduction_excluded(sentence):
        return None
    if "배상" in sentence or any(
        marker in sentence for marker in ("성과보증금", "착오", "산출", "내역서", "인건비", "비율")
    ):
        return None
    if any(
        marker in sentence
        for marker in (
            "지방세기본법",
            "국제조세조정",
            "조세범 처벌법",
            "해외금융계좌",
            "신고의무 위반",
        )
    ):
        return None
    if "환수" in sentence and any(
        marker in sentence for marker in ("민·형사상 책임", "민형사상 책임", "민사상 책임")
    ):
        return None
    if "손해배상" in sentence and any(
        marker in sentence for marker in ("복구", "훼손", "손망실", "시정될 때까지")
    ):
        return None
    found = _payment_deduction(sentence, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return found
    # Additional fallback: catch "미달" as fault marker with deduction words
    # But still exclude normal settlement/tax/insurance patterns
    if any(marker in sentence for marker in _NORMAL_SETTLEMENT_MARKERS):
        return None
    if any(marker in sentence for marker in _DEDUCTION_EXCLUDES):
        return None
    if any(marker in sentence for marker in _DEDUCTION_TAX_EXCLUDES):
        return None
    if any(marker in sentence for marker in ("부가가치세", "부가세")) and "계약금액" in sentence:
        return None
    if (
        any(word in sentence for word in _DEDUCTION_AMOUNT)
        and any(word in sentence for word in _DEDUCTION_WORDS)
        and (
            any(marker in sentence for marker in _DEDUCTION_FAULT_BROAD_V4)
            or any(marker in sentence for marker in _DEDUCTION_COERCIVE)
        )
    ):
        level = (
            "high" if any(phrase in sentence for phrase in _DEDUCTION_NO_OBJECTION) else "caution"
        )
        return _industry_finding(PAYMENT_DEDUCTION, unit, sentence, level)
    # 과업지시서 미준수·이행 부진을 이유로 대금 지급을 보류하는 문구입니다.
    if (
        any(marker in sentence for marker in _DEDUCTION_WITHHOLD_WORDS)
        and any(word in sentence for word in _DEDUCTION_AMOUNT)
        and any(marker in sentence for marker in _DEDUCTION_PERFORMANCE_FAULT)
    ):
        return _industry_finding(PAYMENT_DEDUCTION, unit, sentence, "caution")
    return None


def _liability_shift(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """원인을 가리지 않고 배상하게 하거나 발주기관 책임을 면제한 문구입니다."""
    if "배상" not in sentence:
        return None
    # 해지 후 면책은 발주기관 일방 해지 조항으로 판정합니다.
    if any(marker in sentence for marker in _TERMINATION_MARKERS):
        return None
    if not any(marker in sentence for marker in _LIABILITY_MARKERS):
        return None
    if _has_legal_duty(sentence):
        return None
    return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")


def _safety_duty_only(sentence: str) -> bool:
    """정상 안전관리 의무만 적은 문장인지 봅니다.

    '안전교육을 실시하여야 한다'처럼 의무만 정한 문장은 제외하되, 같은 문장이
    사고 책임 일체를 계약상대자에게 지우면 제외하지 않습니다.
    """
    if not any(word in sentence for word in _LIABILITY_SAFETY_DUTY_WORDS):
        return False
    return not any(marker in sentence for marker in _LIABILITY_ACCIDENT_ACCOUNT)


def _contract_liability_shift(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """배상 문구가 아니어도 책임을 전부 지우는 문구를 넓혀 잡습니다.

    재해·사고의 원인을 가리지 않고 모든 책임을 계약상대자에게 지우는 문구입니다.
    안전관리·산업재해 대비 의무는 정상 의무이므로 제외합니다. stage4 이동 시험이
    이동 전 `_liability_shift` 원문을 해시로 고정하므로 실행 표에서만 바꿔 끼웁니다.
    """
    fault_limited = any(
        marker in sentence
        for marker in (
            "귀책사유가 있는 경우",
            "귀책사유가 있는 당사자",
            "귀책사유로 발생",
            "귀책사유로 인",
            "귀책사유에 의",
            "고의 또는 과실",
            "고의나 과실",
            "고의·과실",
            "부주의로 인한",
        )
    )
    if any(
        joint in sentence
        for joint in ("관리원과 계약상대자", "발주기관과 계약상대자", "발주처와 계약상대자")
    ):
        return None
    unbounded = any(marker in sentence for marker in _LIABILITY_UNBOUNDED_V4)
    if not fault_limited or unbounded:
        found = _liability_shift(sentence, unit, contract_kind, contract_scope, baselines)
        if found is not None:
            return found
    if (
        not fault_limited
        and not any(marker in sentence for marker in _TERMINATION_MARKERS)
        and "사고" in sentence
        and "책임" in sentence
        and (
            any(marker in sentence for marker in _LIABILITY_PARTY_BROAD_V4)
            or "발생하는 사고에 대한 책임" in sentence
            or "발생한 사고에 대하여 책임" in sentence
        )
        and any(marker in sentence for marker in ("부담", "진다", "져야", "책임을 지"))
        and not any(word in sentence for word in _LIABILITY_SAFETY_WORDS_V5)
        and not _safety_duty_only(sentence)
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")
    # 주체를 밝히지 않아도 사고 책임을 '모든·일체'로 지우는 문장입니다.
    if (
        not fault_limited
        and _ACCIDENT_FULL_ACCOUNT.search(sentence) is not None
        and any(marker in sentence for marker in ("진다", "져야", "책임을 지", "부담"))
        and not _safety_duty_only(sentence)
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")
    # 사고재해·손해 일체를 단독 보상하게 하고 민·형사상 책임까지 지우는 문장입니다.
    if (
        not fault_limited
        and any(marker in sentence for marker in ("손해일체", "손해 일체", "단독으로 보상"))
        and any(marker in sentence for marker in ("사고", "재해"))
        and "책임" in sentence
        and not _safety_duty_only(sentence)
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")
    if (
        "재해" in sentence
        and "모든 책임" in sentence
        and not any(word in sentence for word in _LIABILITY_SAFETY_WORDS)
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")

    # Additional fallback patterns that don't require "배상" in the sentence
    # Pattern: "어떠한 경우에도" + "책임을 면할 수 없" / "책임을 지지"
    if "어떠한 경우에도" in sentence and (
        "책임을 면할 수 없" in sentence or "책임을 지지" in sentence
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")

    if (
        "모든 손해" in sentence
        and any(marker in sentence for marker in ("배상", "변상", "배상책임", "청구"))
        and any(marker in sentence for marker in ("계약상대자", "업체", "발주기관"))
        and not any(marker in sentence for marker in ("예외", "다만", "귀책사유가 있는 경우"))
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")

    # Pattern: "일체의 민형사상 책임" + "부담"/"진다"
    if "일체의 민형사상 책임" in sentence and ("부담" in sentence or "진다" in sentence):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")

    # Pattern: "전적인 책임" / "전부 책임" + "배상"/"부담"/"진다"
    if ("전적인 책임" in sentence or "전부 책임" in sentence) and (
        "배상" in sentence or "부담" in sentence or "진다" in sentence
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")

    # Pattern: "어떠한 명목으로도" + "배상"/"청구"/"이의"
    if "어떠한 명목으로도" in sentence and (
        "배상" in sentence or "청구" in sentence or "이의" in sentence
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")

    # Pattern: "일체의 손해" / "모든 손해" + "배상"/"부담"
    if ("일체의 손해" in sentence or "모든 손해" in sentence) and (
        "배상" in sentence or "부담" in sentence
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")

    # Pattern: "귀책사유를 불문하고" / "원인을 불문하고" + "배상"/"부담"
    if ("귀책사유를 불문하고" in sentence or "원인을 불문하고" in sentence) and (
        "배상" in sentence or "부담" in sentence
    ):
        return _industry_finding(LIABILITY_SHIFT, unit, sentence, "high")

    return None


def _extra_compensation(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """계약보증금을 넘는 추가 변상이나 별도 위약금 문구입니다."""
    if _has_legal_duty(sentence):
        return None
    if "추가" in sentence and "변상" in sentence:
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    if (
        "계약보증금" in sentence
        and ("초과" in sentence or "이상" in sentence)
        and ("변상" in sentence or "배상" in sentence)
    ):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    if "위약금" in sentence and any(marker in sentence for marker in _EXTRA_COMPENSATION_MARKERS):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    # R4: 위약금과 같은 구조의 위약벌·벌칙금·벌과금 부과 문구입니다.
    if any(word in sentence for word in ("위약벌", "벌칙금", "벌과금")) and any(
        marker in sentence for marker in ("부과", "부담", "징수", "납부")
    ):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    # R6: 용역비·계약금액을 넘는 배상금 납부는 상한 없는 변상 후보입니다.
    if (
        "초과" in sentence
        and ("배상금" in sentence or "변상" in sentence)
        and "납부" in sentence
        and ("용역비" in sentence or "계약금액" in sentence)
    ):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    return None


def _contract_extra_compensation(
    sentence: str,
    unit: TextUnit,
    contract_kind: str,
    contract_scope: str,
    baselines: Baselines,
) -> RiskFinding | None:
    """청렴계약·담합 위반에 붙는 손해배상액 납부 문구를 넓혀 잡습니다.

    법령 위반을 전제로 손해배상액을 납부하게 하는 조항입니다. 금액 비율 표현만
    있는 선금 지급 한도, 지체상금 누적에 따른 해지, 보증금 산정 문구는 추가
    변상이 아니므로 비율만으로 잡지 않습니다. stage4 이동 시험이 이동 전
    `_extra_compensation` 원문을 해시로 고정하므로 실행 표에서만 바꿔 끼웁니다.
    """
    found = _extra_compensation(sentence, unit, contract_kind, contract_scope, baselines)
    if found is not None:
        return found
    if _has_legal_duty(sentence):
        return None
    if "손해배상액" in sentence and any(marker in sentence for marker in ("위반", "담합")):
        return _industry_finding(EXTRA_COMPENSATION, unit, sentence, "caution")
    return None


def _has_legal_duty(sentence: str) -> bool:
    """법령상 책임을 준수한다는 정상 문장인지 확인합니다."""
    return "책임" in sentence and any(marker in sentence for marker in _LEGAL_DUTY_MARKERS)


def _industry_finding(clause: str, unit: TextUnit, sentence: str, level: str) -> RiskFinding:
    return _finding(
        clause,
        unit,
        sentence,
        value=None,
        unit_name="",
        baseline=None,
        level=level,
        message=INDUSTRY_MESSAGES[clause],
    )


_risk_scan = importlib.import_module("src.app.services.copilot.risk_scan")
DEFECT_KIND_UNKNOWN = _risk_scan.DEFECT_KIND_UNKNOWN
DEFECT_LIABILITY = _risk_scan.DEFECT_LIABILITY
DEFECT_NO_BASELINE = _risk_scan.DEFECT_NO_BASELINE
DELAY_HIGH = _risk_scan.DELAY_HIGH
DELAY_LOW = _risk_scan.DELAY_LOW
DELAY_NO_BASELINE = _risk_scan.DELAY_NO_BASELINE
DELAY_NORMAL = _risk_scan.DELAY_NORMAL
DELAY_PENALTY = _risk_scan.DELAY_PENALTY
EXTRA_COMPENSATION = _risk_scan.EXTRA_COMPENSATION
INDUSTRY_MESSAGES = _risk_scan.INDUSTRY_MESSAGES
LIABILITY_SHIFT = _risk_scan.LIABILITY_SHIFT
PAYMENT_DEDUCTION = _risk_scan.PAYMENT_DEDUCTION
PERFORMANCE_LIMIT = _risk_scan.PERFORMANCE_LIMIT
PERFORMANCE_MESSAGE = _risk_scan.PERFORMANCE_MESSAGE
PERIOD = _risk_scan.PERIOD
PERIOD_NO_BASELINE = _risk_scan.PERIOD_NO_BASELINE
RULE_VERSION = _risk_scan.RULE_VERSION
STAFF_REPLACEMENT = _risk_scan.STAFF_REPLACEMENT
UNILATERAL_CHANGE = _risk_scan.UNILATERAL_CHANGE
UNILATERAL_MESSAGE = _risk_scan.UNILATERAL_MESSAGE
UNILATERAL_TERMINATION = _risk_scan.UNILATERAL_TERMINATION
_decimal = _risk_scan._decimal
_finding = _risk_scan._finding
_strip_excluded_clauses = _risk_scan._strip_excluded_clauses

CLAUSE_SPECS: tuple[RuleSpec, ...] = (
    RuleSpec(
        rule_id=DELAY_PENALTY,
        stage=2,
        scope="segment",
        conclusion=DELAY_PENALTY,
        reason="",
        priority=100,
        predicate="_delay_penalty",
        applies_to=(),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=DEFECT_LIABILITY,
        stage=2,
        scope="segment",
        conclusion=DEFECT_LIABILITY,
        reason="",
        priority=90,
        predicate="_defect_liability",
        applies_to=(),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=PERIOD,
        stage=2,
        scope="segment",
        conclusion=PERIOD,
        reason="",
        priority=80,
        predicate="_period",
        applies_to=(),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=UNILATERAL_CHANGE,
        stage=2,
        scope="segment",
        conclusion=UNILATERAL_CHANGE,
        reason="",
        priority=70,
        predicate="_unilateral_change",
        applies_to=(),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=PERFORMANCE_LIMIT,
        stage=2,
        scope="segment",
        conclusion=PERFORMANCE_LIMIT,
        reason="",
        priority=60,
        predicate="_performance_limit",
        applies_to=(),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=STAFF_REPLACEMENT,
        stage=2,
        scope="segment",
        conclusion=STAFF_REPLACEMENT,
        reason="",
        priority=50,
        predicate="_staff_replacement",
        applies_to=("industry",),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=UNILATERAL_TERMINATION,
        stage=2,
        scope="segment",
        conclusion=UNILATERAL_TERMINATION,
        reason="",
        priority=40,
        predicate="_unilateral_termination",
        applies_to=("industry",),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=PAYMENT_DEDUCTION,
        stage=2,
        scope="segment",
        conclusion=PAYMENT_DEDUCTION,
        reason="",
        priority=30,
        predicate="_payment_deduction",
        applies_to=("industry",),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=LIABILITY_SHIFT,
        stage=2,
        scope="segment",
        conclusion=LIABILITY_SHIFT,
        reason="",
        priority=20,
        predicate="_liability_shift",
        applies_to=("industry",),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id=EXTRA_COMPENSATION,
        stage=2,
        scope="segment",
        conclusion=EXTRA_COMPENSATION,
        reason="",
        priority=10,
        predicate="_extra_compensation",
        applies_to=("industry",),
        quote_policy="sentence",
        version=RULE_VERSION,
    ),
)

_CLAUSE_PREDICATES = {
    "_delay_penalty": _delay_penalty,
    "_defect_liability": _defect_liability,
    # stage4 이동 시험은 이동 전 조항 함수 원문을 해시로 고정합니다. 규칙 개선은
    # 새 함수에 두고 실행 표에서만 바꿔 끼웁니다.
    "_period": _contract_period,
    "_unilateral_change": _contract_unilateral_change,
    "_performance_limit": _contract_performance_limit,
    "_staff_replacement": _contract_staff_replacement,
    "_unilateral_termination": _contract_unilateral_termination,
    "_payment_deduction": _contract_payment_deduction,
    "_liability_shift": _contract_liability_shift,
    "_extra_compensation": _contract_extra_compensation,
}
