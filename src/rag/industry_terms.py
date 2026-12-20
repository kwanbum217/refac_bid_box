"""
src/rag/industry_terms.py

업종어(청소·경비 등) 사전과 공고명 키워드 SQL 조건을 담는 모듈.

업종어는 분야어(공사·물품·용역)와 다른 축입니다. 사용자가 "청소 용역" 처럼 업종을
지목해도 분야 사전만 보면 "용역" 만 남아 업종이 사라지므로, 라벨 -> 공고명 키워드
동의어 표를 여기에 둡니다. 이 표는 query_lexicon 의 분리 이전 상수 계약을 건드리지
않도록 새 모듈에 둡니다.

업종 낱말이 업종 용역이 아닌 다른 낱말 안에 들어 있는 경우를 걸러내는 잡음 규칙
R1~R7 은 docs/analysis/core4_industry_misclass_20261213.md 6절을, F29-1~F29-11 은
docs/analysis/core4_industry_f29_20261213.md 를 따릅니다. 잡음
목록은 이 파일 한 곳에만 두고 SQL 조건과 질의 인식(src/rag/query_planning.py)이
같은 상수를 읽습니다.

1단계에서는 조건 생성 함수만 두고 집계 계층(src/rag/structured_data.py)은 아직
호출하지 않습니다. 조건을 실제로 붙인 계층은 filters["industry_applied"] = True
로 표시해야 하며, 표시가 없으면 응답 단계가 "업종 조건은 적용하지 못했다"고
밝힙니다. 표시가 없는데 조건이 붙은 것처럼 답하면 용역 전체 수치가 업종 수치로
오해됩니다.
"""

from __future__ import annotations

from functools import cache
from typing import Any

from sqlalchemy import Integer, and_, cast, func, literal, not_, or_

# 키워드 근거: .orca/stats_industry_report_20261122.md 4장(인천 용역 5년 표본).
# "미화" 35건은 "환경미화" 변형이고, "위생" 25건은 공식 업종명
# "건물위생관리업"과 같이 쓰입니다. "파견"·"직업소개" 는 4대 업종 명칭
# (근로자파견사업, 직업소개사업)에서 가져왔습니다.
# "보안" 단독은 경비업(경비·경호·보안)과 정보보안이 갈리는 낱말이라 사전에
# 넣지 않습니다. 대신 R5·R5b·R6 잡음 목록을 경비 라벨에 두어, 보안 낱말이
# 들어온 제목·질의에서 IT 보안·보안등을 경비로 읽지 않게 합니다.
INDUSTRY_TERM_KEYWORDS: dict[str, tuple[str, ...]] = {
    "청소": ("청소", "미화", "환경미화"),
    "경비": ("경비", "보안경비"),
    "시설관리": ("시설관리",),
    "파견": ("파견",),
    "직업소개": ("직업소개",),
    "위생": ("위생", "위생관리"),
}
# 공고명에 업종 키워드가 들어 있어도 업종 용역이 아닌 잡음입니다. 업종 낱말을
# 그대로 품은 물품·시설 이름("청소차", "경비실")은 그 낱말 자체가 잡음입니다.
INDUSTRY_TITLE_NOISE_TERMS: dict[str, tuple[str, ...]] = {
    # 2026-12-20: 노면 청소로 생긴 폐토사 처리와 공무직(환경미화원) 단체보험은
    # 청소 용역이 아닙니다(docs/analysis/core4_remain14_20261220.md 3절).
    "청소": ("청소기", "청소용품", "청소차", "폐토사", "단체보험"),
    "경비": ("경비실",),
}
# 잡음 낱말이 있어도 같은 제목에 아래 낱말이 모두 있으면 업종 용역입니다.
# R2: "노면청소차량 운행" 은 실제 위생관리 용역이라 청소차 잡음에서 살립니다.
INDUSTRY_TITLE_NOISE_EXEMPTIONS: dict[str, dict[str, tuple[str, ...]]] = {
    "청소": {
        "청소차": ("노면청소차량", "운행"),
        # 도로변 폐토사 청소용역은 폐기물 처리대행이 아니라 청소용역 자체입니다.
        "폐토사": ("청소용역",),
    },
}
# 잡음 낱말이 있어도 같은 제목에 아래 낱말 중 하나라도 있으면 업종 용역입니다.
# 경비실(T1)은 건물 이름이 아니라 특수경비·시설경비 등 경비 용역 문맥이 있으면
# 실제 경비업 공고이므로 잡음으로 끄지 않습니다. 청소차(T2)도 청소용역 문맥이
# 있으면 차량 명칭 부분일치가 아닌 청소 용역입니다.
INDUSTRY_TITLE_NOISE_CONTEXT_TERMS: dict[str, dict[str, tuple[str, ...]]] = {
    "청소": {
        "청소차": ("청소용역", "청소 용역"),
    },
    "경비": {
        "경비실": ("특수경비", "경비 용역", "경비용역", "시설경비", "경비원", "경비업무"),
    },
}
# 업종 낱말을 품고 있지만 다른 뜻으로 쓰인 낱말입니다. 이 낱말을 지운 뒤에도
# 업종 낱말이 남으면 업종 용역으로 봅니다(별도 청소·경비가 있는 제목 유지).
# R1 청소년, R3 기관명 시설관리공단·공사·재단, R4 하천 시설관리대장,
# R5 IT 보안, R5b 경비보안시스템, R6 보안등, R7 위생점검류가 여기에 해당합니다.
# R8 은 12-15 키 없음 24건 분류에서 원문으로 확인한 업종 오분류(파견 항공권 4건,
# docs/analysis/core4_remain22_20261216.md 3절)입니다.
# F29-1~F29-11 은 키 없는 공고 236건 중 업종 외(F) 29건 판정
# (docs/analysis/core4_industry_f29_20261213.md) 입니다: 위생매립·위생검사,
# 경비함정·경비과학화시스템·환경비사업, 청소지구·환경미화타운, 저수조·저장탱크·
# 처리설비·동력제어반·수경시설 특화 청소, 생활폐기물 청소대행·가로청소 대행.
# 긴 낱말을 먼저 지워야 "경비보안시스템" 이 "보안시스템" 으로 잘못 쪼개지지
# 않으므로 판정할 때 길이 내림차순으로 지웁니다.
INDUSTRY_TITLE_EMBEDDED_TERMS: dict[str, tuple[str, ...]] = {
    "청소": (
        "청소년",
        # 하천 정비공사 이름("심청소하천", "강청소하천")에 든 "청소" 부분 일치입니다.
        # 하천 쓰레기 청소처럼 실제 업무면 "청소" 가 따로 남아 지워지지 않습니다.
        # 이 규칙으로 빠지는 공고 목록은 .orca/evidence/core4_followup/dropped.tsv 입니다.
        "소하천",
        "청소지구",
        "환경미화타운",
        "저수조청소",
        "저수조 청소",
        "저장탱크 내부청소",
        "저장탱크 청소",
        "처리설비 청소",
        "동력제어반 정비 및 청소",
        "수경시설 청소",
        "수경시설 저류조 청소",
        "생활폐기물 수집 운반 청소대행",
        "가로청소 민간대행",
        "가로청소 대행",
        # 2026-12-20: 기관명·지명·선박명·공사명에 든 "청소" 부분 일치와 폐토사·
        # 차량청소 폐기물 처리처럼 청소 업무가 아닌 제목입니다.
        "충청소방학교",
        "청소선 서울916호",
        "청소면 진죽리",
        "청소농어촌 지방상수도",
        "수중구조물 점검(청소)",
        "차량청소 폐기물",
    ),
    "경비": (
        "경비보안시스템",
        "경비과학화시스템",
        "경비함정",
        # 2026-12-20: 경비함·경비정은 함정 이름입니다. '전자경비시스템' 은
        # 무인전자경비시스템·기계경비 업무를 빼므로 잡음 낱말로 두지 않습니다.
        "경비함",
        "경비정",
        "환경비사업",
        "정보보안",
        "보안솔루션",
        "보안시스템",
        "보안장비",
        "보안서버",
        "보안관제",
        "정보보호",
        "보안성",
        "보안서비스",
        "CCTV",
        "보안등",
    ),
    "시설관리": ("시설관리공단", "시설관리공사", "시설관리재단", "시설관리대장"),
    # R8(2026-12-16): 대한민국배구협회 4건처럼 "파견 항공권 발권" 은 여행업(1261·1262)
    # 요건의 대행 용역이라 근로자파견사업(1172) 업종이 아닙니다. 낱말을 좁게 두어
    # 같은 제목에 실제 파견 업무가 남으면 업종 용역으로 유지합니다.
    "파견": (
        "파견 항공권",
        # 2026-12-20: 통학차량 임차의 파견학급과 해외사무소 생필품 발송대행의
        # 파견직원은 근로자파견사업 용역이 아닙니다. '파견직원' 단독은 근로자
        # 파견직원 운영 용역까지 빼므로 공고 문맥을 특정하는 좁은 형태만 둡니다.
        "파견학급",
        "해외사무소 파견직원",
        "파견직원 생필품",
    ),
    "위생": (
        "위생점검",
        "위생교육",
        "위생용품",
        "위생물품",
        "위생매립",
        "위생검사",
        # 2026-12-20: 동물위생시험소·위생처리장·비위생 매립장은 건물위생관리업
        # 용역이 아닙니다. '동물위생' 단독은 동물위생사업소 무인경비 용역까지
        # 걸리므로 시험소·시험연구 문맥만 좁혀 둡니다. '환경위생' 단독은
        # 금융감독원 환경위생관리 용역 같은 위생관리 공고를 빼므로 점검·측정·
        # 소독·지원 문맥만 좁혀 둡니다.
        "동물위생시험",
        "위생처리장",
        "비위생",
        "환경위생(",
        "환경위생 점검",
        "환경위생점검",
        "환경위생 특별",
        "환경위생 측정",
        "환경위생측정",
        "환경위생 및",
        "환경위생개선공사",
        "환경위생지원",
        "환경위생과",
        "환경위생관리자",
        "환경위생관리업무",
        "환경위생관리 교내",
        "환경위생관리 지원",
        "환경위생관리 먹는",
        "환경위생관리 저수조",
        "환경위생관리 용역(",
        "환경위생 관리 용역(",
        "환경위생 지도",
        "환경위생 지원사업",
        "환경위생 종합환경",
        "환경위생관리(",
        "환경위생 관리 매뉴얼",
        "환경위생종합",
    ),
}
# 질문 인식에서 기관명 일부를 업종어로 오인하지 않도록 뒤에 붙는 이름 꼬리를
# 봅니다. "시설관리공단"·"시설관리공사" 는 업종 지목이 아니라 기관명입니다.
# ("인천공항시설관리" 처럼 앞에 이름이 붙은 형태는 어절 시작 규칙이 걷어냅니다.)
INDUSTRY_QUESTION_NOISE_SUFFIXES: dict[str, tuple[str, ...]] = {
    "시설관리": ("공단", "재단", "공사", "대장"),
}


def _sorted_embedded_terms(label: str) -> tuple[str, ...]:
    return tuple(sorted(INDUSTRY_TITLE_EMBEDDED_TERMS.get(label, ()), key=len, reverse=True))


def title_has_industry_work(title: str, label: str) -> bool:
    """제목 한 건이 해당 업종 용역인지 잡음 규칙 R1~R7·F29-1~F29-11 로 판정합니다.

    SQL 조건과 같은 상수를 읽는 판정 함수입니다. 낱말 규칙의 뜻을 문서와 시험이
    같은 기준으로 확인할 수 있게 두며, 업종 코드 보호는 조회 계층이 맡습니다.
    """
    keywords = INDUSTRY_TERM_KEYWORDS.get(label, ())
    text = title or ""
    if not keywords or not text:
        return False
    cleaned = text
    for term in _sorted_embedded_terms(label):
        cleaned = cleaned.replace(term, " ")
    if not any(keyword in cleaned for keyword in keywords):
        return False
    exemptions = INDUSTRY_TITLE_NOISE_EXEMPTIONS.get(label, {})
    context_exemptions = INDUSTRY_TITLE_NOISE_CONTEXT_TERMS.get(label, {})
    for term in INDUSTRY_TITLE_NOISE_TERMS.get(label, ()):
        if term not in text:
            continue
        required = exemptions.get(term, ())
        if required and all(token in text for token in required):
            continue
        context_terms = context_exemptions.get(term, ())
        if context_terms and any(token in text for token in context_terms):
            continue
        return False
    return True


def _embedded_kw_covered_offsets(pattern: str, keyword: str, terms: tuple[str, ...]) -> int:
    covered = 0
    kw_len = len(keyword)
    for offset in range(len(pattern) - kw_len + 1):
        if pattern[offset : offset + kw_len] != keyword:
            continue
        end = offset + kw_len
        overlaps = False
        for term in terms:
            start = 0
            while True:
                found = pattern.find(term, start)
                if found < 0:
                    break
                if found < end and offset < found + len(term):
                    overlaps = True
                    break
                start = found + 1
            if overlaps:
                break
        if overlaps:
            covered += 1
    return covered


@cache
def _embedded_keyword_patterns(label: str) -> tuple[tuple[str, tuple[tuple[str, int], ...]], ...]:
    """업종 낱말이 내장 낱말과 겹쳐 지워지는 자리를 평평한 횟수 조건용 패턴으로 만듭니다."""
    terms = _sorted_embedded_terms(label)
    keywords = INDUSTRY_TERM_KEYWORDS.get(label, ())
    result: list[tuple[str, tuple[tuple[str, int], ...]]] = []
    for keyword in keywords:
        kw_len = len(keyword)
        patterns: set[str] = set()
        for term in terms:
            term_len = len(term)
            for shift in range(-term_len + 1, kw_len):
                left = max(0, shift)
                right = min(kw_len, shift + term_len)
                if left >= right:
                    continue
                if any(keyword[pos] != term[pos - shift] for pos in range(left, right)):
                    continue
                start = min(0, shift)
                end = max(kw_len, shift + term_len)
                chars = [""] * (end - start)
                for pos, char in enumerate(keyword):
                    chars[pos - start] = char
                for pos, char in enumerate(term):
                    chars[shift + pos - start] = char
                patterns.add("".join(chars))
        entries: list[tuple[str, int]] = []
        for pattern in patterns:
            covered = _embedded_kw_covered_offsets(pattern, keyword, terms)
            if covered:
                entries.append((pattern, covered))
        entries.sort(key=lambda item: (-len(item[0]), item[0]))
        count = len(entries)
        coeffs = [[1 if row == col else 0 for col in range(count)] for row in range(count)]
        for row, (pattern, _covered) in enumerate(entries):
            for child in range(row + 1, count):
                child_pattern = entries[child][0]
                if child_pattern in pattern:
                    multiplier = pattern.count(child_pattern)
                    for col in range(count):
                        coeffs[child][col] -= coeffs[row][col] * multiplier
        weights = [0] * count
        for row, (_pattern, covered) in enumerate(entries):
            for col in range(count):
                weights[col] += coeffs[row][col] * covered
        items = tuple(
            (entries[index][0], weights[index]) for index in range(count) if weights[index]
        )
        result.append((keyword, items))
    return tuple(result)


def _occurrence_count_expr(column: Any, term: str) -> Any:
    diff = (func.length(column) - func.length(func.replace(column, term, ""))).self_group()
    return cast(diff.op("/")(literal(len(term))), Integer)


def _embedded_clean_keyword_expr(column: Any, label: str) -> Any:
    expressions: list[Any] = []
    for keyword, weights in _embedded_keyword_patterns(label):
        total = _occurrence_count_expr(column, keyword)
        if not weights:
            expressions.append(total > 0)
            continue
        covered: Any = None
        for pattern, weight in weights:
            occurrence = _occurrence_count_expr(column, pattern)
            if weight == 1:
                part = occurrence
            elif weight == -1:
                part = -occurrence
            else:
                part = occurrence * weight
            covered = part if covered is None else covered + part
        expressions.append(total > covered)
    return or_(*expressions) if expressions else literal(False)


def _title_noise_clause(column: Any, label: str) -> Any:
    """R1~R7·F29 잡음 조건을 SQL 식으로 만듭니다. 잡음이 없으면 None 입니다."""
    clauses: list[Any] = []
    embedded_terms = _sorted_embedded_terms(label)
    if embedded_terms:
        clauses.append(
            and_(
                or_(*[column.contains(term, autoescape=True) for term in embedded_terms]),
                not_(_embedded_clean_keyword_expr(column, label)),
            )
        )
    exemptions = INDUSTRY_TITLE_NOISE_EXEMPTIONS.get(label, {})
    context_exemptions = INDUSTRY_TITLE_NOISE_CONTEXT_TERMS.get(label, {})
    for term in INDUSTRY_TITLE_NOISE_TERMS.get(label, ()):
        term_clause = column.contains(term, autoescape=True)
        exempt_parts: list[Any] = []
        required = exemptions.get(term)
        if required:
            exempt_parts.append(
                and_(*[column.contains(token, autoescape=True) for token in required])
            )
        context_terms = context_exemptions.get(term)
        if context_terms:
            exempt_parts.append(
                or_(*[column.contains(token, autoescape=True) for token in context_terms])
            )
        if exempt_parts:
            exempt_clause: Any = exempt_parts[0] if len(exempt_parts) == 1 else or_(*exempt_parts)
            term_clause = and_(term_clause, not_(exempt_clause))
        clauses.append(term_clause)
    return or_(*clauses) if clauses else None


def _industry_code_protection(column: Any) -> Any:
    """업종 코드가 붙은 공고는 낱말 규칙으로 빼지 않도록 보호하는 조건입니다.

    R1~R7·F29 는 제목만 보므로 코드 보유 복합 계약(예: R26BK01863782)을 잘못 뺄 수
    있습니다. 공고·낙찰 모델의 공고명 열일 때만 업종 코드 EXISTS 를 붙이고,
    그 밖의 시험용 표에서는 None 을 돌려줍니다.
    """
    from src.app.models.bids import BidAnnouncement, BidResult
    from src.app.services.bid_queries import industry_code_match_clause

    table = getattr(column, "table", None)
    if table is BidAnnouncement.__table__:
        return industry_code_match_clause(
            bid_ntce_no_column=BidAnnouncement.bid_ntce_no,
            bid_ntce_ord_column=BidAnnouncement.bid_ntce_ord,
        )
    if table is BidResult.__table__:
        return industry_code_match_clause(
            bid_ntce_no_column=BidResult.bid_ntce_no,
            bid_ntce_ord_column=BidResult.bid_ntce_ord,
        )
    return None


def title_keyword_condition(column: Any, filters: dict[str, Any] | None) -> Any:
    """공고명에 업종 키워드가 든 행만 남기는 조건을 만듭니다.

    filters["title_keywords"] 의 낱말은 OR 로 묶고, 같은 라벨의 잡음 규칙
    R1~R7·F29 는 NOT 으로 걷어냅니다. 잡음 목록은 이 모듈의 상수 한 곳에서 읽어
    SQL 조건과 질의 인식이 어긋나지 않게 합니다. 키워드가 없으면 None 을
    돌려주어 호출한 쪽이 조건을 붙이지 않게 합니다(업종어 없는 질의는 용역
    전체 유지).

    업종 코드가 붙은 공고는 잡음 제외에서 면제합니다. 코드 보유 공고는 제목이
    잡음 낱말만 남아도 실제 업종 요건을 가진 계약이기 때문입니다. 다만 업종
    낱말 자체가 없는 공고까지 통과하면 업종 질의가 전체 목록이 되므로 키워드
    조건은 그대로 둡니다.

    LIKE 와일드카드(%·_)는 autoescape 로 이스케이프합니다. 질문에서 온 낱말이
    검색 패턴이 되어 범위를 넓히지 못하게 하기 위함입니다.
    """
    current = filters or {}
    keywords = [str(keyword) for keyword in current.get("title_keywords") or [] if str(keyword)]
    if column is None or not keywords:
        return None
    label = str(current.get("industry_label") or "")
    condition = or_(*[column.contains(keyword, autoescape=True) for keyword in keywords])
    noise_condition = _title_noise_clause(column, label)
    if noise_condition is None:
        return condition
    protection = _industry_code_protection(column)
    if protection is None:
        return and_(condition, not_(noise_condition))
    # 코드 보유 공고는 잡음으로 빠지는 대신 남깁니다. 업종 낱말 자체가 없는
    # 공고까지 통과시키면 업종 질의가 전체 목록이 되므로, 키워드 조건은 유지한
    # 채 잡음 제외만 코드 보유 여부로 면제합니다.
    return and_(condition, or_(not_(noise_condition), protection))
