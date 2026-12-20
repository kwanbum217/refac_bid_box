"""2026-12-20 4개 업종 키 없음 14건 분류: 업종 잡음과 울산 일반용역 기준 인용."""

from __future__ import annotations

from datetime import date

ULSAN_GENERAL_RULE_ID = "SERVC_LOCAL_ULSAN_20220810_ATTACH_01"

NOISE_TITLES: dict[str, tuple[str, ...]] = {
    "청소": (
        "2026년 충청소방학교 청사관리 위탁(전기·기계) 용역",
        "2027년 충청소방학교(전기, 기계) 안전관리 위탁 용역",
        "청소선 서울916호  선체 및 기관 정비 용역",
        "청소면 진죽리 소규모공공하수처리시설 설치사업 기본 및 실시설계용역",
        "청소농어촌 지방상수도 시설공사 외 1건 통합건설사업관리용역(PQ 후 가격입찰)",
        "2026년 교량 수중구조물 점검(청소) 용역",
        "2026년 도로노면 청소 잔재물(폐토사) 운반·처리 대행 용역",
        "2027년 도로노면청소 폐토사 처리 용역(연간단가)",
        "2027년도 노면청소차량 운행에 따른 폐토사  처리 용역",
        "2027년도 수도권 권역 차량청소 폐기물 위탁처리 용역",
        "2026년 공무직(환경미화원) 단체보험",
    ),
    "위생": (
        "봉화생활폐기물종합위생처리장 가연성생활폐기물 운반용역(긴급)",
        "강화위생처리장 증설공사 기본 및 실시설계 용역(P.Q 후 가격입찰)",
        "2026년 학교 교사 내 환경위생(공기질) 점검 용역",
        "2026년 학교 환경위생관리(교내 소독) 지원 용역",
        "동물위생시험소 2026년 민간검사기관 가금농장 AI 정밀검사 용역",
        "동물위생시험소 2026년 민간검사기관 구제역백신 항체검사 용역(단가계약)",
        "용인시 사용종료 비위생 매립장 토양오염검사 용역",
    ),
    "경비": (
        "26년 3000톤 노후대체 경비함 설계 용역(장기1차)",
        "26년 신형 50톤급 경비정 4척 건조감리용역",
    ),
    "파견": (
        "2026학년도 충주성심학교 청주파견학급 통학차량 임차용역 입찰공고(긴급)",
        "KOICA 해외사무소 파견직원 생필품 발송준비 대행 사업자 선정",
    ),
}

KEPT_TITLES: dict[str, tuple[str, ...]] = {
    "청소": (
        "2026년 정수시설물 청소용역(부평)",
        "2026년 비점오염저감 노면청소차량 운행용역",
        "2027년 국립어린이박물관 특수청소 용역",
        "2027년 과천시 분뇨·개인하수처리시설 청소 및 수집·운반 대행용역(1구역)",
        "2027~2028년 생활폐기물 수집운반 및 거리청소 대행용역(1구역)",
        "체육회관 시설관리(청소·경비) 용역",
        "도로변 폐토사 청소용역",
        "환경위생 청소 용역",
    ),
    "경비": (
        "금융보안원 죽전본원 특수경비 용역 업체 선정",
        "2027년 산본공동구 특수경비용역",
        "[긴급]2026년 광안리해변 야간 안전관리 경비 용역",
        "영천시 운주산승마조련센터 및 동물위생사업소 남부지원 무인경비 용역",
    ),
    "위생": (
        "건물위생관리 용역",
        "위생관리 용역",
        "금융감독원 환경위생관리 용역",
        "환경위생관리 용역",
    ),
    "파견": (
        "2026년 벤처창업진흥 유공 포상 인력 파견 및 관리 위탁 용역",
        "한양사이버대학교 입학상담 전문인력 파견용역(3+1명)",
        "근로자 파견직원 운영 용역",
    ),
}


def test_noise_titles_are_not_industry_work() -> None:
    """원문 과업이 4개 업종이 아닌 제목은 잡음 규칙으로 빠집니다."""
    from src.rag.industry_terms import title_has_industry_work

    for label, titles in NOISE_TITLES.items():
        for title in titles:
            assert not title_has_industry_work(title, label), (label, title)


def test_true_industry_titles_stay() -> None:
    """진짜 청소·경비·위생관리·파견 제목은 잡음 규칙 강화 뒤에도 남습니다."""
    from src.rag.industry_terms import title_has_industry_work

    for label, titles in KEPT_TITLES.items():
        for title in titles:
            assert title_has_industry_work(title, label), (label, title)


def test_electronic_and_machine_security_titles_stay_security() -> None:
    """전자경비시스템·기계경비 공고명은 경비 잡음 규칙에서 빠지지 않습니다."""
    from src.rag.industry_terms import title_has_industry_work

    titles = (
        "무인전자경비시스템 용역 사업자 선정",
        "2020년도 경북대학교 상주캠퍼스 무인전자경비시스템 용역계약",
        "서울캠퍼스 통합전자경비시스템 용역업체 선정",
        "2027년 대전교도소 전자경비시스템  유지관리용역",
        "부산구치소 전자경비시스템 유지보수 용역",
        "I-PLEX 광주 무인기계경비용역(장기계속)",
        "가천대학교 통합경비(G) 및 기계경비(M) 용역 도급 업체 선정",
        "2026년 청사(본청 외 31개소) 무인기계경비 및 CCTV 용역",
    )
    for title in titles:
        assert title_has_industry_work(title, "경비"), title


def test_ulsan_general_citation_attaches_existing_local_rule_key() -> None:
    """울산 공고문 문단 51의 별표 1 '4. 추정가격 2억원 미만인 일반용역' 인용이 지역 규칙 키를 냅니다."""
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    texts = (
        "2027년 시 청사 통합관리 및 복무관리시스템 용역",
        "2. 입찰 및 계약방식 : 총액입찰, 전자입찰, 제한경쟁입찰(소기업·소상공인 간 제한경쟁), "
        "적격심사 대상",
        "나. 예정가격 이하로서 낙찰하한율(87.745%) 이상으로 투찰한 자 중 최저가격 입찰자 순으로 "
        "「울산광역시 일반용역 적격심사 세부기준」(울산광역시 공고 제 2022-1100호) [별표 1] "
        "4. 추정가격 2억원 미만인 일반용역 평가기준에 따라 심사 하여, 종합평점이 95점 이상인 "
        "자를 낙찰자로 결정합니다.",
    )
    segments = tuple(
        TextSegment(file_name="공고문.pdf", location=f"문단 {index + 1}", text=text)
        for index, text in enumerate(texts)
    )
    verdict = judge_notice_texts(segments, notice_date=date(2026, 12, 18), estimated_price=31818182)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == ULSAN_GENERAL_RULE_ID


def test_ulsan_citation_fallback_does_not_match_other_region_standard() -> None:
    """같은 문형이라도 울산광역시 기준이 아니면 울산 키를 주지 않습니다."""
    from src.app.services.evaluation_rules_institution import match_institution_registry_rule_key

    text = (
        "「서울특별시 일반용역 적격심사 세부기준」 [별표 1] 4. 추정가격 2억원 미만인 "
        "일반용역 평가기준에 따라 심사하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
    )
    assert match_institution_registry_rule_key((text,), notice_date=date(2026, 12, 18)) != (
        ULSAN_GENERAL_RULE_ID
    )


def test_ulsan_rule_key_not_attached_without_matching_annex_citation() -> None:
    """울산 기준이라도 별표 인용이 없거나 다른 별표·다른 평점이면 울산 키를 주지 않습니다."""
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    base = (
        "2. 입찰 및 계약방식 : 총액입찰, 전자입찰, "
        "제한경쟁입찰(소기업·소상공인 간 제한경쟁), 적격심사 대상"
    )
    bodies = (
        "「울산광역시 일반용역 적격심사 세부기준」(울산광역시 공고 제 2022-1100호)에 따라 "
        "심사하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        "「울산광역시 일반용역 적격심사 세부기준」(울산광역시 공고 제 2022-1100호) [별표 2] "
        "4. 추정가격 2억원 미만인 일반용역 평가기준에 따라 심사 하여, 종합평점이 95점 이상인 "
        "자를 낙찰자로 결정합니다.",
        "「울산광역시 일반용역 적격심사 세부기준」(울산광역시 공고 제 2022-1100호) [별표 1] "
        "4. 추정가격 2억원 미만인 일반용역 평가기준에 따라 심사 하여, 종합평점이 90점 이상인 "
        "자를 낙찰자로 결정합니다.",
    )
    for body in bodies:
        segments = tuple(
            TextSegment(file_name="공고문.pdf", location=f"문단 {index + 1}", text=text)
            for index, text in enumerate(("2027년 시 청사 통합관리 용역", base, body))
        )
        verdict = judge_notice_texts(
            segments, notice_date=date(2026, 12, 18), estimated_price=31818182
        )
        assert verdict.rule_key != ULSAN_GENERAL_RULE_ID, body

    valid_body = (
        "「울산광역시 일반용역 적격심사 세부기준」(울산광역시 공고 제 2022-1100호) [별표 1] "
        "4. 추정가격 2억원 미만인 일반용역 평가기준에 따라 심사 하여, 종합평점이 95점 이상인 "
        "자를 낙찰자로 결정합니다."
    )
    old_date_segments = tuple(
        TextSegment(file_name="공고문.pdf", location=f"문단 {index + 1}", text=text)
        for index, text in enumerate(("2027년 시 청사 통합관리 용역", base, valid_body))
    )
    old_verdict = judge_notice_texts(
        old_date_segments, notice_date=date(2022, 8, 9), estimated_price=31818182
    )
    assert old_verdict.rule_key != ULSAN_GENERAL_RULE_ID


def test_main_noise_tokens_keep_real_industry_service_titles() -> None:
    """main 의 경비실·청소차 잡음 낱말이 진짜 경비·청소 용역 공고명을 빼지 않습니다."""
    from src.rag.industry_terms import title_has_industry_work

    kept = (
        ("경비", "중저준위 방사성폐기물 처분시설 주정문 경비실 특수경비 용역"),
        ("경비", "경비실 시설경비 용역"),
        (
            "청소",
            "2026년 천변도시고속화도로 청소용역(8.5톤 이상 진공노면청소차 소유 또는 임차 가능자에 한함)",
        ),
        ("청소", "2020년 노면청소차량 대행 청소용역(서부권)"),
    )
    for label, title in kept:
        assert title_has_industry_work(title, label), (label, title)

    noise = (
        ("경비", "한일전산여고 교문 및 경비실 보수공사"),
        ("경비", "경비실 리모델링 공사"),
        ("청소", "2027년도 노면청소차량 운행에 따른 폐토사  처리 용역"),
        ("청소", "청소차량 도색용역"),
    )
    for label, title in noise:
        assert not title_has_industry_work(title, label), (label, title)


def test_noise_context_exemptions_are_in_mysql_sql_predicate() -> None:
    """SQL predicate 경로도 경비실·청소차 문맥 예외 조건을 MySQL 방언 SQL 에 넣습니다."""
    from sqlalchemy import Column, MetaData, String, Table
    from sqlalchemy.dialects import mysql

    from src.rag.industry_terms import title_keyword_condition

    table = Table("titles", MetaData(), Column("bid_ntce_nm", String(200)))
    dialect = mysql.dialect()

    security_sql = str(
        title_keyword_condition(
            table.c.bid_ntce_nm,
            {"industry_label": "경비", "title_keywords": ["경비", "보안경비"]},
        ).compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )
    assert "'경비실'" in security_sql
    for token in ("특수경비", "경비 용역", "경비용역", "시설경비", "경비원", "경비업무"):
        assert f"'{token}'" in security_sql, token

    cleaning_sql = str(
        title_keyword_condition(
            table.c.bid_ntce_nm,
            {"industry_label": "청소", "title_keywords": ["청소", "미화", "환경미화"]},
        ).compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )
    assert "'청소차'" in cleaning_sql
    for token in ("청소용역", "청소 용역"):
        assert f"'{token}'" in cleaning_sql, token


def test_sql_title_predicate_matches_scalar_on_context_samples() -> None:
    """SQLite 임시 표에서 SQL predicate 결과가 scalar 제목 판정과 같습니다."""
    from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert, select

    from src.rag.industry_terms import title_has_industry_work, title_keyword_condition

    samples: dict[str, tuple[tuple[str, ...], tuple[str, ...], list[str]]] = {
        "경비": (
            ("경비", "보안경비"),
            (
                "중저준위 방사성폐기물 처분시설 주정문 경비실 특수경비 용역",
                "경비실 시설경비 용역",
                "한일전산여고 교문 및 경비실 보수공사",
                "경비실 리모델링 공사",
                "경비실 경비원 상주 용역",
            ),
            [
                "중저준위 방사성폐기물 처분시설 주정문 경비실 특수경비 용역",
                "경비실 시설경비 용역",
                "경비실 경비원 상주 용역",
            ],
        ),
        "청소": (
            ("청소", "미화", "환경미화"),
            (
                "2026년 천변도시고속화도로 청소용역(8.5톤 이상 진공노면청소차 소유 또는 임차 가능자에 한함)",
                "2020년 노면청소차량 대행 청소용역(서부권)",
                "2027년도 노면청소차량 운행에 따른 폐토사  처리 용역",
                "청소차량 도색용역",
                "청소차 구매",
            ),
            [
                "2026년 천변도시고속화도로 청소용역(8.5톤 이상 진공노면청소차 소유 또는 임차 가능자에 한함)",
                "2020년 노면청소차량 대행 청소용역(서부권)",
            ],
        ),
    }

    for index, (label, (keywords, titles, expected)) in enumerate(samples.items(), start=1):
        engine = create_engine("sqlite://")
        metadata = MetaData()
        table = Table(
            f"titles_{index}",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("bid_ntce_nm", String(300), nullable=False),
        )
        metadata.create_all(engine)
        with engine.begin() as connection:
            connection.execute(
                insert(table),
                [{"id": i, "bid_ntce_nm": title} for i, title in enumerate(titles, start=1)],
            )
        condition = title_keyword_condition(
            table.c.bid_ntce_nm,
            {"industry_label": label, "title_keywords": list(keywords)},
        )
        with engine.connect() as connection:
            selected = set(
                connection.execute(select(table.c.bid_ntce_nm).where(condition)).scalars()
            )
        scalar = {title for title in titles if title_has_industry_work(title, label)}
        assert selected == scalar, (label, selected ^ scalar)
        assert selected == set(expected), (label, selected)
