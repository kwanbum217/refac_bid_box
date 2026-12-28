"""적격심사 판정의 선언적 규칙 표와 특수 함수.

이 모듈은 r14 기준 ``STANDARD_RULES``·``PATTERN_RULES``의 선언과 적격심사
영역의 특수 함수를 구현합니다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from src.app.services.judge.types import RuleSpec

_CITATION_VERB_WINDOW = 40

# 문단 안에서 적격심사에 직접 서술되는 음성 어구입니다. 입찰자·서류처럼 다른
# 대상에 걸린 "제외·생략" 은 잡지 않도록 사이에 조사·한정어만 허용합니다.
# 사용자 결정(2026-12-25)에 따라 2억원 미만 두 행 동치를 넓힌 시·도입니다. 등록 판본의
# 일반행·단순노무행이 하한율·가격 배점·계수·기준비율·통과점수에서 같아야 합니다.
EQUIVALENT_ROW_EXTENDED_REGIONS = frozenset({"울산광역시", "전북특별자치도", "부산광역시"})

# 시·도 일반용역 기준명 뒤에 지목한 별표 번호입니다. 압축 텍스트에 씁니다.
EQUIVALENT_ROW_CITED_ANNEX = re.compile(
    r"일반용역적격심사(?:(?!별표).){0,80}?별표(\d(?:[-\u2013]\d)?)"
)

# 경상북도 기준 이름 바로 뒤에 별표 번호만 적은 지목입니다. 압축 텍스트에 씁니다. 이름과
# 별표 사이에는 닫는 낫표와 예규 번호·시행일 괄호만 허용해, 다른 법령의 별표
# ('폐기물관리법 시행규칙 [별표 4의3]')는 읽지 않습니다.
GB_ANNEX_ONLY_CITATION = re.compile(
    r"(?:경상북도|경북)일반용역(?:등)?적격심사세부기준[」』\"'\u201d\u2019]?"
    r"(?P<edition>\([^()\[\]]{0,60}\))?"
    r"[<〈\[【(「]?별표(?P<annex>\d)(?!\d|의|[-\u2013~])[>〉\]】)」]?"
    r"(?P<tail>[^.]{0,20})"
)

# 조달청 일반용역 시설분야 별표의 판본 표입니다. (시행일, 규칙 ID, 낙찰하한율) 순이며
# 뒤 판본일수록 뒤에 둡니다. 공고일에 시행 중인 판을 고릅니다.
PPS_STATED_FACILITY_EDITIONS: tuple[tuple[str, str, str], ...] = (
    ("2023-05-01", "SERVC_QUAL_PRE_20230501_ATTACH_01", "87.995"),
    ("2025-09-01", "SERVC_QUAL_PRE_20250901_ATTACH_01", "87.995"),
    ("2026-05-26", "SERVC_QUAL_POST_20260526_ATTACH_01", "89.995"),
)
# 시·도 이름 뒤에 그 시·도의 적격심사 기준 이름이 이어지는 인용입니다. 입찰 참가자의
# 소재지 제한처럼 시·도 이름만 있는 문장은 기준 인용이 아닙니다. 괄호 안 마침표는
# 지나가되 문장 끝 마침표와 조달청 이름은 넘지 않습니다. '적격심사'와 '기준' 사이에는
# 기준 이름에 쓰는 어구만 허용해 '적격심사서류 제출일 기준' 같은 문장은 세지 않습니다.
# '세부기준' 낱말 없이 「광주광역시 일반용역 적격심사」기준처럼 기준 이름을 낫표로 묶어
# 인용한 표기입니다. 시·도 인용으로 읽습니다.
LOCAL_QUOTED_SHORT_CITATION = re.compile(r"[「『][^「」『』]{0,20}일반용역적격심사[」』]기준")
# 발주기관 자체 기준을 적용 기준으로 지목한 표기입니다. 조달청 기준을 '기초로' 만든
# 기관 기준은 조달청 기준 적용 선언이 아닙니다.
PPS_BLOCK_OWN_STANDARD = re.compile(
    r"(?:우리|(?<![해담])당)(?:사무소|청|공사|공단|원|센터|기관|재단)"
    r"(?![\u201c\"'\u2018「『]{0,2}조달청)"
    r"(?:(?!증명|발행|제출)[^」』]){0,40}?세부(?:평가|심사)?(?:기준|지침)"
)
# 시·도 이름이 기준 이름 바로 앞에 붙은 표기입니다. 같은 문장의 소재지 제한에 적힌
# 시·도는 적용 기준 지목으로 보지 않습니다.
PPS_BLOCK_REGION_STANDARD_GAP = (
    r"(?:(?!조달청|업체|적격)[^.」』]){0,20}?(?:일반용역|청사관리)[^.」』]{0,20}?적격심사"
)
PPS_BLOCK_DERIVED_STANDARD = re.compile(
    r"조달청.{0,80}?을기초로.{0,100}?세부(?:평가|심사)?(?:기준|지침)"
)
# 기준서에 인쇄된 가격 산식의 상한 비율("예정가격의 94% 이상인 경우")과 기준비율
# ("(91/100 - 입찰가격/예정가격)")입니다. 공고일 판 등록 규칙 값과 비교합니다.
PRINTED_CAP_RATIO = re.compile(r"예정가격의(?:100분의)?(9\d(?:\.\d+)?)[%\uff05]?이상(?:인)?경우")
PRINTED_BASE_RATIO = re.compile(
    r"(?<![\d.])(9\d(?:\.\d+)?)(?:/100|\}?over\{?100\}?)[-\u2212\u2013]", re.IGNORECASE
)
# 조달청 일반용역 적격심사 세부기준의 판 시행일과 규칙 ID 접두입니다.
PPS_FORMULA_EDITIONS: tuple[tuple[str, str], ...] = (
    ("2023-05-01", "SERVC_QUAL_PRE_20230501"),
    ("2025-09-01", "SERVC_QUAL_PRE_20250901"),
    ("2026-05-26", "SERVC_QUAL_POST_20260526"),
)

# 원문에 인쇄된 80~99% 대의 소수 셋째 자리 율입니다(낙찰하한율 표기).
PRINTED_LOWER_RATE_TOKEN = re.compile(r"(?<![\d.])([89]\d\.\d{3})[%\uff05]")

LOCAL_STANDARD_CITATION = re.compile(
    r"(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충청|충[남북]|전라|전[남북]"
    r"|경상|경[남북]|제주)(?:\((?:(?!조달청)[^()]){0,20}\)|(?!조달청)[^.。]){0,30}?"
    r"적격심사(?:에(?:관한|대한)|낙찰자(?:의)?결정(?:에(?:관한|대한))?)?(?:세부)?(?:기준|지침)"
)
# 시·도 기준 문구가 낙찰자 결정에 쓰인 문장인지 봅니다. 임금 지급 서약처럼 적용·심사와
# 무관한 문장에 적힌 시·도 기준 이름은 조달청 기준 지목을 막지 않습니다.
LOCAL_STANDARD_DECISION_CONTEXT = re.compile(
    r"낙찰자.{0,10}결정|종합평점|하한율|적격심사[^.。]{0,24}(?:적용|의거)"
)
LOCAL_STANDARD_NON_AWARD_CONTEXT = re.compile(r"인건비|노임|임금|근로조건|확약|열람|계약조건")
# 단가 공고 본문에서 금액 구간을 적은 문장을 고를 때 씁니다.
STATED_PRICE_BAND_PRIMARY = re.compile(r"추정가격")
STATED_PRICE_BAND_FALLBACK = re.compile(r"사업예산|용역예정금액")
STATED_PRICE_BAND_DECISION = re.compile(r"낙찰자.{0,10}결정|종합평점|하한율|적용|의거|따라")
STATED_PRICE_BAND_ATTACHMENT_FILE = re.compile(r"적격심사|세부기준|평가기준|지침|별표")
# 행안부 낙찰자 결정기준을 적격심사에 적용한다고 적은 문장입니다. 법령 목록이나 노무비
# 정산 조항의 '입찰 및 계약 집행기준'·'행정안전부 예규'는 적용 기준 인용이 아닙니다.
MOIS_QUALIFICATION_CITATION = re.compile(r"(?=.*적격심사).*지방자치단체입찰시낙찰자결정기준")
# '적격심사평가기준: 「조달청 …'처럼 기준 이름 앞에서 적용 기준임을 밝히는 표기입니다.
PPS_STATED_LABEL_BEFORE = re.compile(r"(?:적격심사|평가|심사)(?:평가)?기준(?:은|:|\uff1a)[「『]?$")
# 조달청 기준 이름 바로 앞의 목록 기호와, 같은 형식의 다음 항목 기호입니다. 목록
# 항목에 적힌 이름은 그 항목 안의 적용 어구만 셉니다.
PPS_STATED_LIST_MARKERS: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = tuple(
    (re.compile(f"(?:{before})[「『]?$"), re.compile(following))
    for before, following in (
        (r"(?<![\d.])\d{1,2}\)", r"(?<![\d.\-(표])\d{1,2}\)"),
        (r"(?<![\d.])\d{1,2}\.", r"(?<![\d.])\d{1,2}\.(?!\d)"),
        # 원문자(①)는 정규화 뒤 맨 숫자가 되므로 뒤에 글자가 오는 숫자를 항목으로 봅니다.
        (
            r"(?<![\d.\-제표])\d{1,2}",
            r"(?<![\d.\-제표])\d{1,2}(?!억|조|항|호|점|원|년|월|일(?!반)|배|천|만)(?=[가-힣\[「『])",
        ),
        (r"[가-하][).]", r"[가-하]\)|(?<![가-힣])[가-하]\."),
    )
)
PPS_STATED_SENTENCE_END = re.compile(r"(?<=[가-힣])\.(?!\d)")
# 기준 이름이 시설분야 별표(5억원 미만 85점)를 가리킨다고 볼 수 있는 표기입니다.
PPS_STATED_FACILITY_DESIGNATION = re.compile(r"별표2(?!\d|의|-)|시설분야|제5조제1항제2호|85점")


_PARAGRAPH_NEGATION = re.compile(
    r"적격심사(?:는|은|이|가|를|의)?"
    r"(?:본|이번|금번|해당|당해)?"
    r"(?:공고|입찰|용역|사업|건|계약)?"
    r"(?:에서는|에서|에는|에|은|는|이|가)?"
    r"(?:비대상|미적용|생략|제외대상|제외|대상아님|대상이아님"
    r"|적용하지않|적용하지아니|실시하지않|시행하지않|하지않|하지아니|없이|없는|없음|미실시|적용되지않|대상이아닌"
    r")"
)

# R7 규칙 표(보고서 표 8 rev.2). r6 보류 문서에만 적용하며, 같은 문단에 적격심사
# 문맥이 있으면 음성(R7-1·R7-2)으로 확정하지 않습니다. 문단에 양성 문맥이 하나라도
# 있으면 음성보다 먼저 양성으로 확정합니다. 기준명 단독은 양성이 아닙니다(R7-4).
_R7_CONTEXT = re.compile(r"적격심사|적격여부를심사|종합평점|통과점수|배점|평점|세부기준")
# 최저가격 어형이 적격심사 순서 문장 안에 들어 있을 때만 저가 확정을 막습니다.
# 제출 서류 별표 안내나 다른 문단의 기준명 언급만으로는 price_only 확정을 막지 않습니다.
_PRICE_ONLY_DOCUMENT_GUARD = re.compile(
    r"(?:최저가격|최저가|최저입찰가격)[^.]{0,120}(?:적격심사|적격여부를심사)"
    r"|(?:적격심사|적격여부를심사)[^.]{0,120}(?:최저가격|최저가|최저낙찰)"
)
_PRICE_ONLY_PARAGRAPH_GUARD = _PRICE_ONLY_DOCUMENT_GUARD

# r8(R-20): "낙찰자 결정 및 적격심사 방법" 같은 머리글만으로 양성이 되지 않게
# 합니다. 번호·기호로 시작하고 서술어 없이 끝나는 짧은 줄을 머리글로 봅니다.
# 머리글 바로 뒤 본문은 기존 문단 판정(양성·음성·보류)이 그대로 처리합니다.
_HEADING_MARKER = re.compile(
    r"^(?:\d{1,3}\s*[.)]|\d{1,3}\s|[①-⑳]|[가-힣][.)]"
    r"|[○●◦•▪■□◆◇▣▶▷※*\-])"
)
_HEADING_MAX_COMPACT = 40
# 점수 기준선·조건이 붙은 줄은 머리글이 아니라 실제 판정 문장입니다. 예:
# "4) 사업수행능력과 입찰가격의 종합평점이 90점 이상인 경우 수행기관으로 지정"
_HEADING_CONTENT = re.compile(r"\d{1,3}(?:\.\d+)?점|이상|이내|경우")
# r9: "낙찰자 선정방법 : 예정가격 최저가로 입찰한자를 낙찰자로 결정",
# "낙찰업체 결정: 예정가격이하 최저가격 입찰업체"처럼 라벨 뒤에 낙찰 방식이
# 붙은 줄은 머리글이 아니라 실제 결정 본문입니다. 줄 전체를 머리글로 지우면
# R7-1 저가 근거가 사라지므로, 결정 표현이 있으면 본문으로 판정합니다.
_HEADING_DECISION_BODY = re.compile(r"최저가|낙찰하한율|예정가격이하|최저금액")
# 콜론이 없어도 결정 표현이 명사구 제목으로 끝나지 않으면 실제 결정 본문입니다.
# 예: "가. 일반경쟁 입찰(예정가격 이하의 총액 최저가 입찰)",
# "※ 제한(지역)경쟁, 단독이행, 총액입찰, 제한적 최저가(낙찰하한율 88%)",
# "다. 낙찰자 결정은 예정가격 이하로서 최저가로 입찰한 자를 낙찰(예정)자로 결정".
# 반대로 "6. 낙찰하한율 심사 후 낙찰자 결정"처럼 '결정·선정' 명사로 끝나는
# 제목 꼴은 머리글로 남깁니다.
_HEADING_DECISION_NOUN_ENDINGS = ("결정", "선정")
# 콜론 없이도 주제·목적격 조사가 붙어 문장으로 읽히는 줄은 제목이 아닙니다.
_HEADING_DECISION_CLAUSE = re.compile(r"결정은|선정은|로서|자로")
# 다만 "적격심사미실시"처럼 직접 부정이 함께 있는 줄은 양성 근거가 될 수
# 없으므로 종전처럼 머리글로 두어 근거에서 제외합니다.
_HEADING_DIRECT_NEGATION = re.compile(r"미실시|비대상|대상아님|대상이아님|생략|없이|제외")
# "라벨 : 본문"에서 라벨은 머리글이므로 본문 근거만 인정합니다. 라벨이 짧고
# 콜론 뒤에 결정 표현이 있을 때 라벨 구간만 근거에서 제외합니다.
_HEADING_LABEL_COLON = re.compile("[:\uff1a]")
_HEADING_LABEL_MAX_COMPACT = 20
_LABEL_COLON_STRIP = ".,:;·…\"')]}>"
# r8 재작업(리뷰 B1): 머리글은 명사구입니다. 줄 안에 서술어·연결어미가 있거나
# 서술어가 명사형(함·임·됨)으로 끝나면 실제 본문 문장으로 봅니다. 예:
# "가. 적격심사대상 용역이며, ... 전자입찰로만", "2. 적격심사에 따라 낙찰자를
# 선정함", "나. 낙찰자 결정은 ... 세부기준(예규)」에 따라".
_HEADING_PREDICATE = re.compile(
    r"하며|이며|이고|하여|되어|의한|의해|따라|의거|대하여|관하여|기로"
    r"|합니다|입니다|습니다|됩니다|한다|된다|이다|아니다"
    r"|이상인|이내인|미만인|초과인|로만"
)
_HEADING_VERBAL_ENDINGS = (
    "함",
    "임",
    "됨",
    "음",
    "만",
    "까지",
    "부터",
    "따라",
    "따름",
    "의해",
    "의한",
)
_PREDICATE_ENDINGS = (
    "합니다",
    "입니다",
    "습니다",
    "됩니다",
    "한다",
    "된다",
    "이다",
    "아니다",
    "있다",
    "없다",
    "하며",
    "하고",
    "하여",
    "되어",
    "이며",
    "이고",
    "해요",
    "예요",
    "이에요",
    "세요",
    "어요",
    "아요",
    "지요",
    "네요",
)

_R7_QUALIFICATION_CONTEXT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"적격심사[^.]{0,80}?종합평점[^.]{0,30}?(?:이상|이내)",
        r"적격심사[^.]{0,40}?세부기준[^.]{0,40}?에준",
        # Q-23 관찰: 기준명 뒤 꼬리는 서류·배점표를 단순 언급해도 양성이 됐습니다.
        # 종합평점 기준선, 낙찰자 결정, 배점과 결정이 함께 있는 문장만 인정합니다.
        r"(?:건설엔지니어링|건설기술|기술·학술|기술학술)[^.]{0,30}?적격심사"
        r"[^.]{0,40}?(?:낙찰자)?결정기준"
        r"[\s\S]{0,200}?(?:"
        r"종합평점[^.]{0,30}?(?:이상|이내)"
        r"|낙찰자(?:로|를|가)?(?:결정|선정)"
        r"(?!기준|방법|절차|에서|관련|예정|공고|내용|통보|서류|사항)"
        r"|배점[^.]{0,20}?(?:종합평점|낙찰자)"
        r")",
        r"적격심사대상(?:용역|자)?[^.]{0,80}?종합평점[^.]{0,30}?(?:이상|이내)",
    )
)

_R7_LOW_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"낙찰하한율[^.]{0,30}?(?:최저가격|최저가)",
        r"\d{1,3}(?:\.\d+)?%이상(?:견적제출자|견적서제출자|입찰자)[^.]{0,20}?최저가",
        r"최저가견적서제출자",
        r"최저가격(?:을|으로)?(?:제출|입찰)한(?:자|업체)",
        r"최저가격(?:으로)?(?:견적서를)?제출한자",
        r"최저가격입찰서",
        r"최저가격으로제출한자",
        r"최저가로입찰한자",
        r"예정가격이하최저가격",
        r"제한적최저가",
        r"최저가입찰(?:이다|방식|제|로)",
        r"예산금액이하최저가",
        r"총액최저가",
    )
)

_R7_OTHER_METHOD_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"우선협상대상자",
        r"협상에의한(?:낙찰자|계약)",
        r"설계공모",
        r"간이공모",
        r"시장조사",
        r"취소공고",
        r"공고(?:를)?취소",
        r"등록명부공고",
        r"수행기관지정",
        r"지정및평가방법",
        r"소액수의",
    )
)

R7_LOW_PRICE_RULE_ID = "R7-1_low_price"
R7_OTHER_METHOD_RULE_ID = "R7-2_other_method"
R7_QUALIFICATION_CONTEXT_RULE_ID = "R7-3_qualification_context"

# R8-B1(2026-12-04): 보류 문서에 남은 저가 어형 가운데 조사 6.1절 표 11 에서
# 현재 qualification 반례 0건으로 확인한 다섯 어형만 넣습니다. 띄어쓰기와
# 비율 괄호 표기는 압축 텍스트에서 자동으로 흡수되므로, 단어 범위를 넓히지
# 않습니다. '예정가격 이하 최저가' 단독, '제한적 최저가' 단독처럼 반례가 많은
# 어형은 넣지 않습니다.
_R8B1_LOW_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"낙찰하한율(?:\(\d{1,3}(?:\.\d+)?%\))?이상투찰자중(?:에서)?직상위자(?:를|가|는)?"
        r"낙찰자(?:로|를)?(?:결정|선정)",
        r"예정가격이하(?:로서|서|의)?최저가(?:격)?(?:을)?제시업체(?:를|가|는)?"
        r"(?:낙찰자(?:로|를)?(?:결정|선정)|선정)",
        r"총액-최저가",
        r"최저입찰대상자(?:를|가|는)?낙찰자(?:로|를)?(?:선정|결정)",
        r"점수가동일한경우(?:에는|에|는)?최저가공사비업체(?:로|를|가)?(?:선정|결정)",
    )
)
# 문서 단위 가드입니다. 어느 문단이든 적격심사 계열 어구가 있으면 적용하지
# 않습니다. 이 규칙은 보류로 끝난 문서에만 호출되므로 적격 확정을 뒤집지 않습니다.
_R8B1_DOCUMENT_GUARD = re.compile(r"적격심사|종합평점|통과점수|배점|평점|세부기준")
R8B1_LOW_PRICE_RULE_ID = "R8-B1_low_price_safe"

# r13(2026-12-04): r11 검수지 6장 표 2 첫 행의 조건부 후보입니다. 보류 문서에
# 남은 저가 낙찰 어형 세 갈래를 문서 단위로 좁혀 회복합니다.
#   - 예정가격 이하 ... 최저가
#   - 최저가(격)으로 입찰
#   - 최저가격 (으로) (견적서를) 제출한 자
# R8-B1 과 같은 적격심사 계열 문서 가드를 먼저 적용하고, 아래 심사 예외도 함께
# 봅니다. 이 규칙은 보류로 끝난 문서에만 호출되므로 확정 판정을 뒤집지 않습니다.
_R13_LOW_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"예정가격이하[^.]{0,24}?최저가(?:격)?",
        r"최저가(?:격)?(?:으로|로)입찰",
        r"최저가격(?:으로)?(?:견적서를)?제출(?:한)?자",
    )
)
_R13_DOCUMENT_GUARD = _R8B1_DOCUMENT_GUARD
# 심사해 낙찰자를 정하는 문장은 점수·배점이 없어도 자격 심사 절차이므로 저가
# 낙찰 어형만으로 아님을 확정하지 않습니다. 압축 텍스트에는 공백이 없으므로
# '심사하여'와 '심사를 하여'를 모두 `심사(?:를)?하여`로 잡고, '입찰자격심사'와
# '입찰자격 심사'는 뒤따르는 낙찰자 결정 어구와 함께 걸립니다. 원문 캐시 전수
# 측정에서 반례를 막는 어구는 이 하나뿐이어서 가장 좁은 집합으로 둡니다.
_R13_SCREENING_EXCEPTION = re.compile(r"심사(?:를)?하여[^.]{0,60}?낙찰자")
R13_CONDITIONAL_LOW_PRICE_RULE_ID = "R13-1_low_price_conditional"

# r14(2026-12-04): 사용자 검수 정답에서 확인한 두 문구 유형입니다.
# (가) "국가를 당사자로 하는 계약에 관한 법률 시행령 제42조 및 조달청 일반용역
# 적격심사 세부기준"처럼 법령 조항과 적격심사 기준을 함께 인용한 항목이 낙찰자
# 결정·낙찰 방식 맥락에 있으면 적격심사로 확정합니다. 참가자격·서류 제출 맥락의
# 단순 인용은 확정하지 않습니다.
R14_CONTRACT_ARTICLE_RULE_ID = "R14-1_contract_article_decision"
_R14_CONTRACT_ARTICLE = re.compile(
    r"국가를당사자로하는계약에관한법률[「」『』\[\]()<>《》]{0,4}"
    r"(?:시행령)?[「」『』\[\]()<>《》]{0,4}제42조(?:제\d+항)?"
)
_R14_CONTRACT_STANDARD = re.compile(r"조달청(?:일반)?용역적격심사세부기준|일반용역적격심사세부기준")

# (나) "제한적 최저가(낙찰하한율)" 계열 낙찰 방식 표현입니다. 낙찰하한율 이상
# 최저가격 낙찰, 87.995% 이상 제출자 중 최저가격 낙찰, 제한적·제한 최저가 어형을
# 잡습니다. 같은 문서에 종합평점·배점·심사표 같은 적격심사 배점 신호가 있으면
# 실제 적격심사 문서일 수 있으므로 확정하지 않습니다. 기준 이름만 인용한 문장은
# 낙찰 방식이 최저가이면 배점 신호로 보지 않습니다.
R14_LIMITED_LOW_PRICE_RULE_ID = "R14-2_limited_low_price"
_R14_LIMITED_LOW_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"제한적최저가(?:\(낙찰하한율[^)]*\))?|제한최저가(?:\(낙찰하한율[^)]*\))?",
        r"낙찰하한율(?:\(\d{1,3}(?:\.\d+)?%\))?이상.{0,40}?최저가",
        r"\d{1,3}(?:\.\d+)?%이상(?:으로)?.{0,30}?최저가격",
    )
)
_R14_SCORING_GUARD = re.compile(
    r"종합평점|통과점수|배점|평점|심사표"
    r"|\d{2,3}(?:\.\d+)?점(?:이상|이내)"
    r"|심사(?:하며|하여)[^.]{0,60}?낙찰자"
)
_R14_LIMITED_PRICE_IN_ITEM = re.compile(r"(?:낙찰하한율|%이상).{0,40}?최저가")
_R14_DECISION_CONTEXT = re.compile(
    r"낙찰자(?:의|로|를|가)?(?:결정|선정|지정)"
    r"|낙찰방법|낙찰방식"
    r"|계약상대자(?:의|로|를|가)?(?:결정|선정)"
)
_R14_SECTION_HEADING = re.compile(r"^\d{1,3}[.)]")
_R14_CONTEXT_WINDOW = 12
# 기준명과 적용 서술어가 서로 다른 문단에 끊긴 r14 인용을 같은 파일·같은 절 안에서만
# 이어 읽는 최대 문단 수와 절 머리글 경계입니다.
_R14_SPLIT_CITATION_MAX_PARAGRAPHS = 5
_R14_SPLIT_CLAUSE_BOUNDARY = re.compile(r"^(?:\d{1,3}[.)]|[가-하][.)]|[①-⑳])")

# 5장 2·3번: 서류·입찰자처럼 다른 대상에 걸린 제외는 공고 전체의 적격심사 부정이
# 아닙니다. '서류 미첨부시 적격심사 대상에서 제외(실격처리)' 유형을 걸러 냅니다.
_DOCUMENT_NEGATION_CONTEXT = re.compile(
    r"서류|미첨부|미제출|첨부하지|제출하지|신청서|증빙|평가대상"
)

# 문장 주어가 특정 입찰자·조건이면 그 제외는 공고 전체 부정이 아닙니다. '적격심사
# 제출마감일까지 입찰업체가 부도 상태인 경우 해당 업체를 적격심사에서 제외합니다',
# '낙찰하한선 미만으로 투찰한 업체에 대해서는 적격심사를 실시하지 않습니다' 처럼
# 업체·입찰자에게 걸린 제외는 공고 전체에 걸린 부정이 아닙니다. 문단의 같은 문장
# 안에서만 보고, 진짜 부정 문단(적격심사 비대상 선언)은 그대로 둡니다.
_BIDDER_SCOPE_CONTEXT = re.compile(r"업체|입찰자|공동수급체|구성원|낙찰대상자|투찰자|부적격")
_BIDDER_SCOPE_WINDOW = 40
_BIDDER_SCOPE_SEARCH = 120

# 5장 4·5번: 안전점검 비용구간 표가 실제 방식을 정하는 경우입니다. 1억원 미만은
# 사업수행능력 평가 없이 가격순위로, 5천만원 미만은 입찰가격으로만 평가합니다.
_COST_BAND_PRICE_ONLY = re.compile(
    r"사업수행능력(?:평가)?(?:없이|없음|생략)|평가없이|평가생략"
    r"|입찰가격으로만평가|가격순위"
)
_DECLARED_COST = re.compile(
    r"(?:점검비용|안전점검비용|용역비|사업비)[^0-9]{0,12}"
    r"(\d{1,3}(?:,\d{3})+|\d{4,})\s*원"
)
_BAND_UNDER_100M = re.compile(r"(?:점검비용)?1억원미만|1억미만")
_BAND_UNDER_50M = re.compile(r"\[?점검비용5천만원미만\]?")

# 인용 등급표(감사 6.3). A=직접 부정, B=방식 문장+결정 동사, C=본문 방식 어구,
# D=제목·머리글, E=보일러플레이트. 점수가 낮을수록 좋은 인용입니다.
_GRADE_A = 0
_GRADE_B = 1
_GRADE_C = 2
_GRADE_D = 3
_GRADE_E = 4

# 계약 방식이 드러나는 어구입니다. 제목에만 있는 약한 어구(시장조사·지정공고·
# 취소공고·등록명부·재공고)는 강한 어구로 세지 않습니다.
_QUOTE_STRONG_METHOD = re.compile(
    r"수의계약|수의견적|소액수의|협상에의한|협상적격자|우선협상|최저가|추첨"
    r"|입찰취소|취소합니다|설계공모|제안공모|가격평가100|가격순위|지명경쟁"
    r"|견적제출|견적공고|전자견적|소액견적"
)
_QUOTE_WEAK_METHOD = re.compile(
    r"시장조사|수행기관|지정공고|취소공고|등록명부|모집공고|재공고|공모"
)
# 기존 인용이 이미 3.1 분류의 방식 어구를 담고 있으면 그대로 둡니다. 인용 교정은
# 근거가 전혀 없는 2.5% 만 건드립니다.
_QUOTE_ACCEPTED_METHOD = re.compile(
    r"수의계약|수의견적|소액수의|협상에의한|협상적격자|우선협상|최저가|추첨"
    r"|입찰취소|취소합니다|취소공고|재공고|설계공모|제안공모|가격평가100"
    r"|가격순위|지명경쟁|견적제출|견적공고|전자견적|소액견적|공모|지정공고"
    r"|모집공고"
)
_QUOTE_TITLE_ENDINGS = ("공고", "공지", "안내", "알림", "모집", "통보")

_QUOTE_DECISION_VERB = re.compile(
    r"낙찰자(?:로|를|가)?(?:결정|선정)"
    r"|낙찰(?:업체|자)(?:로|를)?(?:결정|선정)"
    r"|계약(?:상대자|대상자)(?:로|를)?(?:결정|선정)"
    r"|(?:결정|선정|지정)(?:합니다|한다|하였|됨|됩니다|되며)"
    r"|입찰(?:을)?취소(?:합니다|한다|하였|됨|공고)"
    r"|협상에의한[^.]{0,20}?체결"
    r"|지정(?:하고자|하며)"
)
# 자격·서류·안내 문장은 방식 어구가 섞여 있어도 인용으로 쓰지 않습니다.
_QUOTE_NOISE = re.compile(
    r"본점|소재지|콜센터|금품|향응|이해충돌|입찰참가자격|숙지|이의신청"
    r"|제출서류|제출기한|확인서|계약체결에필요한서류|부패|뇌물|청렴"
    r"|사업자등록증|위임장|제출부탁|제출하여야|참가자격|제출일시"
)

_QUOTE_PARENTHESIZED = re.compile(r"\([^()]*\)")


def _is_colonless_decision_heading(compact: str) -> bool:
    """콜론 없는 줄이 결정 표현을 담은 명사구 머리글 꼴인지 판정합니다."""
    body = compact.rstrip(_LABEL_COLON_STRIP)
    if not body.endswith(_HEADING_DECISION_NOUN_ENDINGS):
        return False
    return _HEADING_DECISION_CLAUSE.search(body) is None


def _is_heading_line(line: str) -> bool:
    """번호·기호로 시작하는 명사구 머리글인지 판정합니다.

    서술어나 연결어미가 있는 실제 본문 문장(문단 경계 절단, 괄호 꼬리, 함·임
    어미 포함), 낙찰 방식이 붙은 "라벨 : 본문" 줄, 결정 방식을 나열한 줄은
    머리글로 보지 않습니다.
    """
    normalized = unicodedata.normalize("NFKC", line).strip()
    compact = "".join(normalized.split())
    if not compact or len(compact) > _HEADING_MAX_COMPACT:
        return False
    if _HEADING_MARKER.match(normalized) is None:
        return False
    if _HEADING_CONTENT.search(compact) is not None:
        return False
    if _label_prefix_length(compact):
        return False
    if (
        _HEADING_LABEL_COLON.search(compact) is None
        and _HEADING_DECISION_BODY.search(compact) is not None
        and _HEADING_DIRECT_NEGATION.search(compact) is None
        and not _is_colonless_decision_heading(compact)
    ):
        return False
    body = compact.rstrip(".,:;·…\"')]}>")
    if body.endswith(_PREDICATE_ENDINGS) or body.endswith("다"):
        return False
    if _HEADING_PREDICATE.search(body) is not None:
        return False
    return not body.endswith(_HEADING_VERBAL_ENDINGS)


def _heading_spans(raw_text: str) -> list[tuple[int, int]]:
    """머리글 줄과 라벨 구간이 차지하는 압축 텍스트 구간을 돌려줍니다."""
    spans: list[tuple[int, int]] = []
    start = 0
    for line in raw_text.splitlines():
        compact = _normalize(line).compact
        length = len(compact)
        if length:
            if _is_heading_line(line):
                spans.append((start, start + length))
            else:
                prefix = _label_prefix_length(compact)
                if prefix:
                    spans.append((start, start + prefix))
        start += length
    return spans


def _heading_only(segment_text: str, start: int, end: int) -> bool:
    """근거 구간이 머리글 줄 안에만 있으면 양성 근거로 세지 않습니다."""
    return any(
        span_start <= start and end <= span_end
        for span_start, span_end in _heading_spans(segment_text)
    )


def _body_compact(compact: str, segment_text: str) -> str:
    """머리글 줄을 지운 본문 압축 텍스트를 돌려줍니다. 위치는 보존합니다."""
    spans = _heading_spans(segment_text)
    if not spans:
        return compact
    chars = list(compact)
    for start, end in spans:
        for offset in range(start, min(end, len(chars))):
            chars[offset] = " "
    return "".join(chars)


def _bidder_scope_negation(compact: str, start: int, end: int) -> bool:
    """부정 어구가 특정 입찰자·조건에 걸렸는지 봅니다.

    '적격심사 제출마감일까지 입찰업체가 부도 상태인 경우 해당 업체를 적격심사에서
    제외합니다', '낙찰하한선 미만으로 투찰한 업체에 대해서는 적격심사를 실시하지
    않습니다' 처럼 문장 주어가 입찰자인 제외는 공고 전체 부정이 아닙니다. 적격심사
    자체에 걸린 직접 부정(비대상·대상아님)은 그대로 부정으로 남깁니다.
    """
    phrase = compact[start:end]
    if "비대상" in phrase or "대상아님" in phrase or "대상이아님" in phrase:
        return False
    search_start = max(0, start - _BIDDER_SCOPE_SEARCH)
    sentence_start = compact.rfind(".", search_start, start) + 1
    comma_start = compact.rfind(",", search_start, start) + 1
    semicolon_start = compact.rfind(";", search_start, start) + 1
    boundary = max(sentence_start, comma_start, semicolon_start)
    scope = compact[max(boundary, start - _BIDDER_SCOPE_WINDOW) : start]
    return _BIDDER_SCOPE_CONTEXT.search(scope) is not None


def _document_negation(compact: str, start: int, end: int) -> bool:
    """서류·입찰자 등 다른 대상의 제외를 공고 전체 부정으로 읽지 않습니다."""
    phrase = compact[start:end]
    # '비대상·대상아님'은 문서가 아니라 적격심사 자체에 걸린 직접 부정입니다.
    # 문서 미첨부 문맥이 앞에 있어도 이 부정은 공고 전체 판정을 뒤집습니다.
    if "비대상" in phrase or "대상아님" in phrase or "대상이아님" in phrase:
        return False
    before = compact[max(0, start - 30) : start]
    after = compact[end : end + 20]
    return _DOCUMENT_NEGATION_CONTEXT.search(before) is not None or "실격" in after


def _declared_cost(compact: str) -> int | None:
    match = _DECLARED_COST.search(compact)
    if match is None:
        return None
    return int(match.group(1).replace(",", ""))


def _cost_band_price_only(compact: str, declared_cost: int | None = None) -> bool:
    """안전점검 비용구간이 가격순위·평가 생략을 지시하면 그 구간 방식을 따릅니다."""
    if _COST_BAND_PRICE_ONLY.search(compact) is None:
        return False
    if _BAND_UNDER_100M.search(compact) is not None:
        return True
    if _BAND_UNDER_50M.search(compact) is None:
        return False
    cost = _declared_cost(compact)
    if cost is None:
        cost = declared_cost
    return cost is not None and cost < 50_000_000


def _quote_title_like(quote: str) -> bool:
    """짧고 명사형 공고 제목 꼴이면 제목으로 봅니다."""
    compact = re.sub(r"\s+", "", quote).rstrip(".,:;·…\"')]}>")
    if len(compact) > 60:
        return False
    return compact.endswith(_QUOTE_TITLE_ENDINGS)


def _strip_parentheses(compact: str) -> str:
    """괄호 안 내용을 지운 문자열을 돌려줍니다. 괄호는 겹칠 수 있습니다."""
    while True:
        stripped = _QUOTE_PARENTHESIZED.sub("", compact)
        if stripped == compact:
            return compact
        compact = stripped


def _grade_quote(quote: str | None, kind: str, heading: bool) -> tuple[int, str]:
    """인용 문자열의 근거 등급과 사유 코드를 돌려줍니다."""
    compact = re.sub(r"\s+", "", quote or "")
    if kind == KIND_BOILERPLATE:
        return _GRADE_E, QUOTE_BASIS_BOILERPLATE_ONLY
    if kind == KIND_NEGATION and compact:
        # 제목·머리글에 있어도 "적격심사 비대상" 같은 직접 부정은 A 등급입니다.
        return _GRADE_A, QUOTE_BASIS_EXPLICIT_NEGATION
    # 청렴서약문의 "입찰(수의계약 포함)"처럼 괄호 안에만 방식 어구가 있으면
    # 부적격 근거가 아니므로 방식 어구로 세지 않습니다.
    evidence = _strip_parentheses(compact)
    strong = _QUOTE_STRONG_METHOD.search(evidence) is not None
    weak = _QUOTE_WEAK_METHOD.search(evidence) is not None
    decision = _QUOTE_DECISION_VERB.search(compact) is not None
    noise = _QUOTE_NOISE.search(compact) is not None
    if noise:
        return _GRADE_E, QUOTE_BASIS_NO_EVIDENCE
    if (
        "추첨" in compact
        and re.search(r"예비가격|기초금액", compact) is not None
        and re.search(r"낙찰자|계약상대자|우선협상", compact) is None
    ):
        # 예비가격 추첨은 낙찰자 선정 방식이 아니라 가격 산정 절차입니다.
        return _GRADE_E, QUOTE_BASIS_NO_EVIDENCE
    if strong:
        grade = _GRADE_B if decision else _GRADE_C
    elif weak and decision and len(compact) <= 140:
        grade = _GRADE_B
    else:
        return _GRADE_E, QUOTE_BASIS_NO_EVIDENCE
    if heading or _quote_title_like(quote or ""):
        return _GRADE_D, QUOTE_BASIS_HEADING_ONLY
    if grade == _GRADE_B:
        return grade, QUOTE_BASIS_CONTRACT_METHOD
    return grade, QUOTE_BASIS_METHOD_MENTION


def _scan_method_quote(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> _QuoteCandidate | None:
    """문서 전체에서 등급이 가장 좋은 방식 문장을 찾습니다."""
    best: _QuoteCandidate | None = None
    for index, (segment, text) in enumerate(prepared):
        priority = _file_priority(segment.file_name)
        for order, sentence in enumerate(_SENTENCE_SPLIT.split(text.display)):
            quote = sentence.strip()
            if not quote:
                continue
            grade, basis = _grade_quote(quote, KIND_NEGOTIATION, _is_heading_line(quote))
            if grade > _GRADE_C:
                continue
            candidate = _QuoteCandidate(grade, basis, index, order, quote)
            if best is None or (
                candidate.grade,
                -priority,
                candidate.index,
                candidate.order,
            ) < (
                best.grade,
                -_file_priority(prepared[best.index][0].file_name),
                best.index,
                best.order,
            ):
                best = candidate
    return best


def _negative_quote(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    index: int,
    start: int,
    end: int,
    *,
    kind: str,
) -> tuple[str | None, str]:
    """부적격 판정의 인용을 등급표에 따라 다시 고릅니다(감사 6.3~6.5)."""
    segment, text = prepared[index]
    quote = _quote(text, start, end)
    heading = _heading_only(segment.text, start, end)
    title_like = _quote_title_like(quote or "")
    grade, basis = _grade_quote(quote, kind, heading)
    if grade <= _GRADE_C:
        return quote, basis
    # 이미 3.1 방식·부정 어구를 담은 인용은 교정 대상이 아닙니다. 다만 제목·머리글,
    # 보일러플레이트성 문장은 다시 고릅니다.
    compact = re.sub(r"\s+", "", quote or "")
    evidence = _strip_parentheses(compact)
    if (
        kind != KIND_NEGATION
        and quote
        and not heading
        and not title_like
        and _QUOTE_NOISE.search(compact) is None
        and _QUOTE_ACCEPTED_METHOD.search(evidence)
    ):
        return quote, QUOTE_BASIS_METHOD_MENTION
    best = _scan_method_quote(prepared)
    if best is not None:
        return best.quote, best.basis
    if kind == KIND_BOILERPLATE:
        return None, QUOTE_BASIS_BOILERPLATE_ONLY
    if heading:
        return None, QUOTE_BASIS_HEADING_ONLY
    return None, QUOTE_BASIS_NO_EVIDENCE


def _r7_fallback(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """r6 보류 문서에만 적용하는 r7 규칙(R7-1·R7-2·R7-3)입니다.

    문단 단위로 양성을 먼저 모으고, 양성 문단이 없을 때만 음성을 봅니다. 같은
    문단에 적격심사·배점 문맥이 있으면 저가·다른 방식으로 확정하지 않습니다.
    기준명만 있는 문단은 어느 쪽으로도 확정하지 않습니다(R7-4).
    """
    positives: list[tuple[int, int, int]] = []
    negatives: list[tuple[int, int, int, str, str]] = []
    for index, (segment, text) in enumerate(prepared):
        body = _body_compact(text.compact, segment.text)
        matched_positive = None
        for pattern in _R7_QUALIFICATION_CONTEXT_PATTERNS:
            match = pattern.search(body)
            if match is not None:
                matched_positive = (index, match.start(), match.end())
                break
        if matched_positive is not None:
            positives.append(matched_positive)
            continue
        if _R7_CONTEXT.search(body) is not None:
            continue
        for pattern in _R7_LOW_PRICE_PATTERNS:
            match = pattern.search(body)
            if match is not None:
                negatives.append(
                    (
                        index,
                        match.start(),
                        match.end(),
                        R7_LOW_PRICE_RULE_ID,
                        REASON_PRICE_ONLY,
                    )
                )
                break
        else:
            for pattern in _R7_OTHER_METHOD_PATTERNS:
                match = pattern.search(body)
                if match is not None:
                    negatives.append(
                        (
                            index,
                            match.start(),
                            match.end(),
                            R7_OTHER_METHOD_RULE_ID,
                            REASON_NEGOTIATION,
                        )
                    )
                    break

    def _negative_verdict(
        index: int, start: int, end: int, rule_id: str, reason: str
    ) -> ReclassVerdict:
        segment = prepared[index][0]
        quote, quote_basis = _negative_quote(prepared, index, start, end, kind=KIND_NEGOTIATION)
        return ReclassVerdict(
            verdict=VERDICT_NOT_QUALIFICATION,
            reason=reason,
            rule_id=rule_id,
            quote=quote,
            quote_basis=quote_basis,
            file_name=segment.file_name,
            location=segment.location,
        )

    if positives:
        index, start, end = positives[0]
        segment, text = prepared[index]
        standard = _best_standard(_standard_matches(text))
        if standard is None and "건설엔지니어링" in text.compact[start:end]:
            standard = _construction_standard_rule()
        return ReclassVerdict(
            verdict=VERDICT_QUALIFICATION,
            reason=REASON_QUALIFICATION_DECISION,
            standard_name=standard.name if standard is not None else None,
            standard_issuer=standard.issuer if standard is not None else None,
            standard_ref=_standard_ref(text.display) if standard is not None else None,
            rule_key=_standard_rule_key(standard, text),
            rule_id=R7_QUALIFICATION_CONTEXT_RULE_ID,
            pass_score=_pass_score(text.display),
            quote=_quote(text, start, end),
            file_name=segment.file_name,
            location=segment.location,
        )
    if negatives:
        index, start, end, rule_id, reason = negatives[0]
        return _negative_verdict(index, start, end, rule_id, reason)
    return None


def _r8b1_safe_low_price(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 R8-B1 의 좁은 저가 어형 다섯 개만 아님으로 회복합니다.

    문서 어디든 적격심사 계열 어구가 있으면 적용하지 않습니다. 호출부가 보류로
    끝난 문서에만 부르므로, 이미 확정된 적격 판정을 뒤집지 않습니다.
    """
    document = "".join(text.compact for _segment, text in prepared)
    if _R8B1_DOCUMENT_GUARD.search(document) is not None:
        return None
    for segment, text in prepared:
        for pattern in _R8B1_LOW_PRICE_PATTERNS:
            match = pattern.search(text.compact)
            if match is None:
                continue
            return ReclassVerdict(
                verdict=VERDICT_NOT_QUALIFICATION,
                reason=REASON_PRICE_ONLY,
                rule_id=R8B1_LOW_PRICE_RULE_ID,
                quote=_quote(text, match.start(), match.end()),
                file_name=segment.file_name,
                location=segment.location,
            )
    return None


def _r13_evidence_segments(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> list[tuple[TextSegment, _NormalizedText]]:
    """계약일반조건·입찰유의서·청렴서약 계열을 제외한 판정 근거만 돌려줍니다.

    보일러플레이트 문서의 문장이 저가 낙찰 어형을 막거나 만들지 않게 합니다.
    문서 종류 표는 method_reclass_rules 의 정본을 그대로 씁니다(지연 import 로
    순환 import 를 피합니다).
    """
    from src.app.services.method_reclass_rules import _NON_EVIDENCE_DOCS, _document_kind

    return [
        (segment, text)
        for segment, text in prepared
        if _document_kind(segment.file_name) not in _NON_EVIDENCE_DOCS
    ]


def _r13_conditional_low_price(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 저가 낙찰 어형 세 갈래를 조건부로 아님으로 회복합니다.

    판정 근거 문서 안에 적격심사 계열 어구가 있거나 심사로 낙찰자를 정하는
    문장이 있으면 적용하지 않습니다. 호출부가 보류로 끝난 문서에만 부르므로,
    이미 확정된 적격·비적격 판정을 뒤집지 않습니다.
    """
    evidence = _r13_evidence_segments(prepared)
    document = "".join(text.compact for _segment, text in evidence)
    if _R13_DOCUMENT_GUARD.search(document) is not None:
        return None
    if _R13_SCREENING_EXCEPTION.search(document) is not None:
        return None
    for segment, text in evidence:
        body = _body_compact(text.compact, segment.text)
        for pattern in _R13_LOW_PRICE_PATTERNS:
            match = pattern.search(body)
            if match is None:
                continue
            return ReclassVerdict(
                verdict=VERDICT_NOT_QUALIFICATION,
                reason=REASON_PRICE_ONLY,
                rule_id=R13_CONDITIONAL_LOW_PRICE_RULE_ID,
                quote=_quote(text, match.start(), match.end()),
                file_name=segment.file_name,
                location=segment.location,
            )
    return None


def _r14_decision_context(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    index: int,
) -> bool:
    """r14 항목이 낙찰자 결정·낙찰 방식 맥락에 있는지 판정합니다.

    같은 항목에 결정 표현이 있으면 참이고, 없으면 같은 파일의 앞선 항목을
    거슬러 올라가 가장 가까운 번호 절 머리글이 결정 맥락인지 봅니다. 번호 절
    머리글을 만나면 그 절 안에서만 판단하므로 입찰참가자격 절의 인용은
    확정하지 않습니다.
    """
    segment, text = prepared[index]
    if _R14_DECISION_CONTEXT.search(text.compact) is not None:
        return True
    lower = max(-1, index - _R14_CONTEXT_WINDOW - 1)
    for cursor in range(index - 1, lower, -1):
        previous_segment, previous_text = prepared[cursor]
        if previous_segment.file_name != segment.file_name:
            return False
        compact = previous_text.compact
        if _R14_SECTION_HEADING.match(compact) is not None:
            return _R14_DECISION_CONTEXT.search(compact) is not None
    return False


def _r14_split_citation_text(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
    file_name: str | None,
    location: str | None,
) -> str | None:
    """r14 인용 문단과 같은 파일·같은 절의 바로 뒤 문단을 이어 붙입니다.

    기준명·고시 번호·별표 번호·시설분야 표지·적용 서술어가 여러 문단에 나뉜 공고에서만
    근거 창을 넓힙니다. 다음 번호·기호 절 머리글을 만나거나 파일이 바뀌면 멈추고,
    이어지는 문단이 없으면 None 을 돌려줍니다.
    """
    if not file_name or not location:
        return None
    start: int | None = None
    for index, (segment, _text) in enumerate(prepared):
        if segment.file_name == file_name and segment.location == location:
            start = index
            break
    if start is None:
        return None
    segment, text = prepared[start]
    parts = [text.compact]
    for cursor in range(start + 1, len(prepared)):
        next_segment, next_text = prepared[cursor]
        if next_segment.file_name != segment.file_name:
            break
        compact = next_text.compact
        if _R14_SPLIT_CLAUSE_BOUNDARY.match(compact) is not None:
            break
        parts.append(compact)
        if len(parts) >= _R14_SPLIT_CITATION_MAX_PARAGRAPHS:
            break
    if len(parts) == 1:
        return None
    return "".join(parts)


def _r14_contract_article_decision(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 제42조·적격심사 기준 동시 인용을 적격심사로 회복합니다.

    법령 조항과 조달청 일반용역 적격심사 세부기준이 같은 항목에 함께 있고 그
    항목이 낙찰자 결정·낙찰 방식 맥락일 때만 확정합니다. 호출부가 보류로
    끝난 문서에만 부르므로 기존 확정 판정을 뒤집지 않습니다.
    """
    for index, (segment, text) in enumerate(prepared):
        article = _R14_CONTRACT_ARTICLE.search(text.compact)
        if article is None:
            continue
        standard = _R14_CONTRACT_STANDARD.search(text.compact)
        if standard is None:
            continue
        if not _r14_decision_context(prepared, index):
            continue
        document = " ".join(item.compact for _segment, item in prepared)
        if (
            _R14_LIMITED_PRICE_IN_ITEM.search(text.compact) is not None
            and _R14_SCORING_GUARD.search(document) is None
        ):
            # 같은 항목이 낙찰하한율 이상 최저가격 낙찰을 지시하고 배점 신호가
            # 문서에 없으면 제한적 최저가 공고이므로 기준 인용만으로 확정하지
            # 않습니다.
            continue
        matched = _best_standard(_standard_matches(text))
        start = min(article.start(), standard.start())
        end = max(article.end(), standard.end())
        return ReclassVerdict(
            verdict=VERDICT_QUALIFICATION,
            reason=REASON_QUALIFICATION_DECISION,
            standard_name=matched.name if matched is not None else None,
            standard_issuer=matched.issuer if matched is not None else None,
            standard_ref=_standard_ref(text.display) if matched is not None else None,
            rule_key=_standard_rule_key(matched, text),
            rule_id=R14_CONTRACT_ARTICLE_RULE_ID,
            pass_score=_pass_score(text.display),
            quote=_quote(text, start, end),
            file_name=segment.file_name,
            location=segment.location,
        )
    return None


def _r14_limited_low_price(
    prepared: Sequence[tuple[TextSegment, _NormalizedText]],
) -> ReclassVerdict | None:
    """보류 문서에서 제한적 최저가(낙찰하한율) 낙찰 어형을 아님으로 회복합니다.

    같은 문서에 종합평점·배점 같은 적격심사 배점 신호가 있으면 실제 적격심사
    문서일 수 있으므로 적용하지 않습니다. 호출부가 보류로 끝난 문서에만
    부르므로 기존 확정 판정을 뒤집지 않습니다.
    """
    document = "".join(text.compact for _segment, text in prepared)
    if _R14_SCORING_GUARD.search(document) is not None:
        return None
    for index, (segment, text) in enumerate(prepared):
        if not _r14_decision_context(prepared, index):
            continue
        body = _body_compact(text.compact, segment.text)
        for pattern in _R14_LIMITED_LOW_PRICE_PATTERNS:
            match = pattern.search(body)
            if match is None:
                continue
            return ReclassVerdict(
                verdict=VERDICT_NOT_QUALIFICATION,
                reason=REASON_PRICE_ONLY,
                rule_id=R14_LIMITED_LOW_PRICE_RULE_ID,
                quote=_quote(text, match.start(), match.end()),
                file_name=segment.file_name,
                location=segment.location,
            )
    return None


from src.app.services import method_reclass_rules as _legacy_rules  # noqa: E402
from src.app.services.method_reclass_rules import (  # noqa: E402
    _SENTENCE_SPLIT,
    KIND_BOILERPLATE,
    KIND_NEGATION,
    KIND_NEGOTIATION,
    KIND_POSITIVE,
    KIND_PRICE_ONLY,
    QUOTE_BASIS_BOILERPLATE_ONLY,
    QUOTE_BASIS_CONTRACT_METHOD,
    QUOTE_BASIS_EXPLICIT_NEGATION,
    QUOTE_BASIS_HEADING_ONLY,
    QUOTE_BASIS_METHOD_MENTION,
    QUOTE_BASIS_NO_EVIDENCE,
    REASON_BOILERPLATE,
    REASON_CONTRACT_METHOD,
    REASON_DESIGNATION,
    REASON_LOWER_LIMIT,
    REASON_NEGATION,
    REASON_NEGOTIATION,
    REASON_PRICE_ONLY,
    REASON_QUALIFICATION_DECISION,
    REASON_QUANTITATIVE_SCORING,
    REASON_SCORE_TABLE,
    REASON_STANDARD_CITATION,
    REASON_TARGET_DECLARATION,
    REASON_THRESHOLD_SCORE,
    RULE_VERSION,
    VERDICT_NOT_QUALIFICATION,
    VERDICT_QUALIFICATION,
    ReclassVerdict,
    TextSegment,
    _best_standard,
    _construction_standard_rule,
    _file_priority,
    _label_prefix_length,
    _normalize,
    _NormalizedText,
    _pass_score,
    _quote,
    _QuoteCandidate,
    _standard_matches,
    _standard_ref,
    _standard_rule_key,
)

STANDARD_SPECS: tuple[RuleSpec, ...] = (
    RuleSpec(
        rule_id="g2b_general_service",
        stage=2,
        scope="segment",
        conclusion="standard",
        reason=REASON_STANDARD_CITATION,
        priority=10,
        match="조달청(?:일반)?용역적격심사세부기준|조달청적격심사세부기준|조달청기술용역적격심사세부기준|조달청공고제2026-260호|조달청공고제2026-390호",
        params={
            "name": "조달청 일반용역 적격심사 세부기준",
            "issuer": "조달청",
            "rule_key": "SERVC_QUAL_POST_20260526_ATTACH_01",
            "registry_source": "조달청 공고 제2026-260호",
        },
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="mois_local_decision",
        stage=2,
        scope="segment",
        conclusion="standard",
        reason=REASON_STANDARD_CITATION,
        priority=20,
        match="지방자치단체입찰시낙찰자결정기준|지방자치단체입찰및계약집행기준|행정안전부예규",
        params={
            "name": "행정안전부 지방자치단체 입찰시 낙찰자 결정기준",
            "issuer": "행정안전부",
            "rule_key": "SERVC_LOCAL_MOIS_TECH_20250701_1E_2E",
            "registry_source": "행정안전부 예규 제325호",
        },
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="construction_engineering_qualification",
        stage=2,
        scope="segment",
        conclusion="standard",
        reason=REASON_STANDARD_CITATION,
        priority=30,
        match="건설엔지니어링적격심사(?:및|과|와)?협상에의한낙찰자결정기준|건설엔지니어링적격심사(?:및|과|와)?낙찰자결정기준",
        params={
            "name": "건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준",
            "issuer": "국토교통부",
            "rule_key": None,
            "registry_source": None,
        },
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="institution_qualification",
        stage=2,
        scope="segment",
        conclusion="standard",
        reason=REASON_STANDARD_CITATION,
        priority=60,
        match="적격심사세부기준",
        params={
            "name": "기관 적격심사 세부기준",
            "issuer": None,
            "rule_key": None,
            "registry_source": None,
        },
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="generic_qualification",
        stage=2,
        scope="segment",
        conclusion="standard",
        reason=REASON_STANDARD_CITATION,
        priority=90,
        match="적격심사기준",
        params={
            "name": "적격심사 세부기준",
            "issuer": None,
            "rule_key": None,
            "registry_source": None,
        },
        version=RULE_VERSION,
    ),
)


PATTERN_SPECS: tuple[RuleSpec, ...] = (
    RuleSpec(
        rule_id="P1_screening_composite_score",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUALIFICATION_DECISION,
        priority=94,
        match="적격심사[^.]{0,80}?종합평점[^.]{0,30}?(?:이상|이내)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P1_lock_decision_context",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUALIFICATION_DECISION,
        priority=92,
        match="(?:(?<=\\d부)|(?<!부))적격심사[^.]{0,60}?낙찰자(?:로|를|가)?(?:결정|선정|지정)(?!기준|방법|절차|에서|관련|예정|공고|내용|통보|서류|사항)|낙찰자(?:로|를|가)?(?:결정|선정|지정)(?!기준|방법|절차|에서|관련|예정|공고|내용|통보|서류|사항)[^.]{0,60}?(?:(?<=\\d부)|(?<!부))적격심사",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P1_lower_limit_composite_score",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUALIFICATION_DECISION,
        priority=85,
        match="낙찰하한율.{0,200}?종합평점[^.]{0,40}?(?:이상|이내)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P1_scoring_formula",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUANTITATIVE_SCORING,
        priority=82,
        match="(?:수행능력|기술능력|사업수행능력)\\d{1,3}점[^.]{0,20}?입찰가격\\d{1,3}점|[Pp][Qq]평가[^.]{0,20}?가격점수",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P1_composite_decision",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUALIFICATION_DECISION,
        priority=83,
        match="(?:입찰가격점수|용역수행능력점수|수행능력점수)[^.]{0,80}?종합평점[^.]{0,30}?(?:이상|이내)[^.]{0,40}?낙찰자",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P1_composite_acceptance",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUALIFICATION_DECISION,
        priority=83,
        match="(?:종합평점|종합점수)[^.]{0,60}?(?:이상|이내)[^.]{0,60}?(?:낙찰자|업체|자)[를로]?(?:결정|선정|합니다)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P1_score_threshold_decision",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUALIFICATION_DECISION,
        priority=82,
        match="(?:적격심사|이행능력심사)(?:[^.]|(?<=\\d)\\.(?=\\d)){0,150}?\\d{2,3}(?:\\.\\d+)?점이상(?:(?:[^.]|(?<=\\d)\\.(?=\\d)){0,60}?(?:낙찰자|업체|자)[를로]?(?:결정|선정|합니다)|인자(?:다|임)?$)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P1_standard_capability_review",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUALIFICATION_DECISION,
        priority=82,
        match="적격심사세부기준(?:[^.]|(?<=\\d)\\.(?=[\\d)])){0,200}?(?:에따라|에서정하는바에따라)(?:[^.]){0,60}?계약이행능력을심사하여(?:낙찰자를)?결정",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P1_pass_threshold",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_THRESHOLD_SCORE,
        priority=90,
        match="적격심사통과점수|통과점수[^.]{0,10}?\\d+(?:\\.\\d+)?점",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P2_target_declaration",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_TARGET_DECLARATION,
        priority=88,
        match="적격심사대상(?=[^가-힣]|입니다|으로서|으로써|이며|이고|용역|입찰|계약|공고)|적격심사대상$",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P3_contract_method",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_CONTRACT_METHOD,
        priority=90,
        match="(?:계약|낙찰)방법[^.]{0,12}?적격심사|적격심사(?:에의한)?(?:계약|낙찰제)|적격심사낙찰제",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P4_lower_limit_screening",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_LOWER_LIMIT,
        priority=86,
        match="낙찰하한율[^.]{0,80}?심사[^.]{0,60}?낙찰자",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P5_score_table",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_SCORE_TABLE,
        priority=84,
        match="적격심사항목및배점기준|적격심사(?:항목|배점)기준",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P5_performance_score",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_SCORE_TABLE,
        priority=83,
        match="사업수행능력[^.]{0,20}?배점[^.]{0,40}?종합평점[^.]{0,16}?\\d{1,3}(?:\\.\\d+)?점",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P5_qualification_composite",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_SCORE_TABLE,
        priority=84,
        match="사업수행능력[^.]{0,60}?종합평점[^.]{0,30}?(?:이상|이내)[^.]{0,40}?(?:지정|선정|결정)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P6_designation_screening",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_DESIGNATION,
        priority=86,
        match="적격심사(?:결과|에의한|의한)?종합평점[^.]{0,40}?(?:지정|선정|결정|최고|가장높)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="P6_qualification_designation",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_DESIGNATION,
        priority=85,
        match="적격심사(?:및|과|와)?(?:지정|선정)(?!기준|방법|절차|제외|대상|서류|통보|신청)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="N1_explicit_negation",
        stage=2,
        scope="segment",
        conclusion=KIND_NEGATION,
        reason=REASON_NEGATION,
        priority=90,
        match="적격심사(?:는|를|가|대상|대상은|대상이)?(?:비대상|생략|미적용|제외대상|대상아님|대상이아님|아닙니다|아님|면제|없이|없는|없음|미실시|적용되지않|대상이아닌)|적격심사(?:는|를|가)?(?:하지않|하지아니|실시하지않|시행하지않)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="N2_contract_boilerplate",
        stage=2,
        scope="segment",
        conclusion=KIND_BOILERPLATE,
        reason=REASON_BOILERPLATE,
        priority=50,
        match="적격심사관련사항(?:의)?이행|적격심사(?:관련)?사항의이행|계약예규[^.]{0,10}?적격심사기준",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="N3_negotiation_tech_eval",
        stage=2,
        scope="segment",
        conclusion=KIND_NEGOTIATION,
        reason=REASON_NEGOTIATION,
        priority=50,
        match="협상에의한계약|협상적격자|제안서[^.]{0,10}?(?:정량|기술)평가",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="N4_submission_clause",
        stage=2,
        scope="segment",
        conclusion=KIND_BOILERPLATE,
        reason=REASON_BOILERPLATE,
        priority=50,
        match="기술자보유현황(?:의)?심사|적격심사서류(?:제출마감일|제출일|제출기한)|적격심사(?:신청서|포기서|신청용)|적격심사(?:대상자|대상자는|당시)[^.]{0,40}?(?:본점|소재지|제출일|통보일|제출마감)|적격심사당시제출한내용",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="N5_guide_listing",
        stage=2,
        scope="segment",
        conclusion=KIND_BOILERPLATE,
        reason=REASON_BOILERPLATE,
        priority=50,
        match="낙찰자가없는경우[^.]{0,30}?재공고|입찰(?:관련)?규정을숙지|관련법령에따라입찰관련규정",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="N6_post_contract_evaluation",
        stage=2,
        scope="segment",
        conclusion=KIND_BOILERPLATE,
        reason=REASON_BOILERPLATE,
        priority=50,
        match="계약(?:이행)?(?:완료)?후[^.]{0,20}?적격심사|적격심사[^.]{0,20}?(?:이행평가|성과평가)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_boilerplate_ineligible",
        stage=2,
        scope="segment",
        conclusion=KIND_BOILERPLATE,
        reason=REASON_BOILERPLATE,
        priority=50,
        match="적격심사결과부적격|부적격판정|적격심사탈락|적격심사미통과|적격심사(?![,·ㆍ]낙찰자결정등?에서제외)[^.]{0,20}?(?:제외|면제)|입찰참가자격[^.]{0,20}?적격심사",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_boilerplate_documents",
        stage=2,
        scope="segment",
        conclusion=KIND_BOILERPLATE,
        reason=REASON_BOILERPLATE,
        priority=50,
        match="적격심사(?:에필요한|에관한|관련)?서류|적격심사[^.]{0,30}?(?:서류제출|제출기한)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_boilerplate_contract",
        stage=2,
        scope="segment",
        conclusion=KIND_BOILERPLATE,
        reason=REASON_BOILERPLATE,
        priority=50,
        match="계약일반조건[^.]{0,40}?적격심사|적격심사[^.]{0,40}?계약일반조건|적격심사[^.]{0,30}?(?:이의제기|이의신청)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_price_only",
        stage=2,
        scope="segment",
        conclusion=KIND_PRICE_ONLY,
        reason=REASON_PRICE_ONLY,
        priority=50,
        match="최저가격(?:으로)?낙찰|최저가낙찰|최저입찰가격|최저가(?:격)?(?:입찰자|낙찰)|추첨(?:에의|으로|방식)|수의견적|입찰가격100점|가격평가100%|가격순위|수행능력평가(?:생략|없음|미실시)|최저가격으로입찰한(?:자|업체)|기술제안서[^.]{0,20}?평가후최저가",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_performance_eval_omitted",
        stage=2,
        scope="segment",
        conclusion=KIND_NEGATION,
        reason=REASON_NEGATION,
        priority=50,
        match="별도의이행능력평가는실시하지않습니다",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_method_selection_highest_score",
        stage=2,
        scope="segment",
        conclusion=KIND_NEGATION,
        reason=REASON_NEGATION,
        priority=50,
        match="최고점수를받은자를공법선정자로선정한다",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_method_selection_highest_score_short",
        stage=2,
        scope="segment",
        conclusion=KIND_NEGATION,
        reason=REASON_NEGATION,
        priority=50,
        match="최고점을획득한공법선정",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_price_evaluation_lowest_proposal",
        stage=2,
        scope="segment",
        conclusion=KIND_NEGATION,
        reason=REASON_NEGATION,
        priority=50,
        match="-가격평가:제안최저가평가방식",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="positive_qualification_lowest_price_priority_negotiation",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_QUALIFICATION_DECISION,
        priority=80,
        match=r"\(적격심사\)최저가업체우선협상",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_price_lowest_bidder_under_estimated",
        stage=2,
        scope="segment",
        conclusion=KIND_PRICE_ONLY,
        reason=REASON_PRICE_ONLY,
        priority=50,
        match=r"가\.낙찰자결정은예정가격\(단일예가\)이하최저가투찰자로합니다",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_price_lowest_proposer_selected",
        stage=2,
        scope="segment",
        conclusion=KIND_PRICE_ONLY,
        reason=REASON_PRICE_ONLY,
        priority=50,
        match=r"가\.최저가가격제안사1?개선정",
        version=RULE_VERSION,
    ),
    # 표 순서가 규칙 선택 순서입니다(먼저 맞은 규칙을 씁니다). 승인된 보완 규칙은
    # 기존 규칙과 겹칠 때 기존 규칙의 이름표를 빼앗지 않도록 표 맨 뒤에 둡니다.
    RuleSpec(
        rule_id="positive_method_field_qualification_target",
        stage=2,
        scope="segment",
        conclusion=KIND_POSITIVE,
        reason=REASON_TARGET_DECLARATION,
        priority=89,
        match=r"입찰방법:?총액입찰,?제한경쟁,?적격심사대상(?=[^가-힣]|$|입니다)",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_qualification_non_target_sentence",
        stage=2,
        scope="segment",
        conclusion=KIND_NEGATION,
        reason=REASON_NEGATION,
        priority=91,
        match=r"적격심사비대상입니다",
        version=RULE_VERSION,
    ),
    RuleSpec(
        rule_id="negative_quantitative_qualitative_evaluation",
        stage=2,
        scope="segment",
        conclusion=KIND_NEGOTIATION,
        reason=REASON_NEGOTIATION,
        priority=50,
        match=r"정량적평가\([^)]{0,12}?점\)\+정성적평가\([^)]{0,12}?점\)",
        version=RULE_VERSION,
    ),
)


# 플러그인을 먼저 import 한 경우에도 기존 모듈의 공개 표를 같은 값으로 채운다.
_legacy_rules.STANDARD_RULES = _legacy_rules._standard_rules_from_specs()
_legacy_rules.PATTERN_RULES = _legacy_rules._pattern_rules_from_specs()
