"""R25BK00788552 문단 29 판정 입력 누락 조사 회귀 시험.

조사 결과 문단 29 는 HWP 추출과 엔진 입력에 모두 있었다. 보류로 남은 원인은
입찰유의서 보일러플레이트의 심사 문장이 R13 저가 낙찰 회복을 막은 것이었다.
판정 근거 문서만 R13 가드와 심사 예외를 검사하도록 고친다.
"""

from __future__ import annotations

R25BK_NOTICE_SEGMENTS = [
    (
        "입찰공고문.hwp",
        "문단 5",
        "라. 입찰방법: 제한경쟁입찰 (제시한 입찰참가자격을 갖춘 업체 중 "
        "예정가격 이하 최저가를 제시한 업체 낙찰)",
    ),
    ("입찰공고문.hwp", "문단 28", "5. 낙찰자 결정 방법"),
    (
        "입찰공고문.hwp",
        "문단 29",
        "가. 유효 입찰자 중 본 대학교 예정가격 이하 최저가 제시한 입찰자를 낙찰자로 결정한다.",
    ),
    (
        "입찰공고문.hwp",
        "문단 30",
        "나. 동일가격입찰인 경우 국가를 당사자로 하는 계약에 관한 법률 시행령 "
        "제47조 및 입찰유의서에 의하여 낙찰자를 결정한다.",
    ),
]

R25BK_INSTRUCTIONS_BOILERPLATE = (
    "입찰유의서.pdf",
    "쪽 3",
    "약이행능력을 심사하여 낙찰자를 결정하는 등 낙찰자 결정에 장시간이 소요되는 "
    "경우에는 그러하지 아니할 수 있다.",
)


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_instructions_boilerplate_does_not_block_r13_low_price_recovery() -> None:
    verdict = _judge(*R25BK_NOTICE_SEGMENTS, R25BK_INSTRUCTIONS_BOILERPLATE)

    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "price_only"
    assert verdict.rule_id == "R13-1_low_price_conditional"
    assert verdict.file_name == "입찰공고문.hwp"


def test_r13_evidence_segments_exclude_boilerplate_documents() -> None:
    from src.app.services.judge.plugins.method_reclass import _r13_evidence_segments
    from src.app.services.method_reclass_rules import TextSegment, _normalize

    prepared = []
    for file_name, location, text in (
        ("입찰공고문.hwp", "문단 29", "가. 유효 입찰자 중 예정가격 이하 최저가 제시한 입찰자"),
        ("입찰유의서.pdf", "쪽 3", "심사하여 낙찰자를 결정하는 경우"),
        ("용역계약일반조건.hwp", "문단 1", "심사하여 낙찰자를 결정하는 경우"),
        ("청렴이행 서약서.hwp", "문단 1", "심사하여 낙찰자를 결정하는 경우"),
        ("과업지시서.hwp", "문단 1", "과업 범위"),
    ):
        segment = TextSegment(file_name=file_name, location=location, text=text)
        prepared.append((segment, _normalize(text)))

    kept = [segment.file_name for segment, _text in _r13_evidence_segments(prepared)]

    assert kept == ["입찰공고문.hwp", "과업지시서.hwp"]


def test_hwp_records_keep_heading_and_body_paragraph_units() -> None:
    from src.app.services.attachments import hwp

    def para(text: str) -> list[tuple[int, int, bytes]]:
        encoded = text.encode("utf-16-le") + b"\r\x00"
        return [
            (hwp.HWPTAG_PARA_HEADER, 0, b""),
            (hwp.HWPTAG_PARA_TEXT, 1, encoded),
        ]

    records = [
        hwp.Record(tag_id=tag_id, level=level, data=data)
        for tag_id, level, data in (
            *para("5. 낙찰자 결정 방법"),
            *para(
                "가. 유효 입찰자 중 본 대학교 예정가격 이하 최저가 제시한 입찰자를 낙찰자로 결정한다."
            ),
        )
    ]
    units, *_ = hwp._records_to_units(records, 1, 0, 0)

    assert [unit.unit_type for unit in units] == ["para", "para"]
    assert units[0].text == "5. 낙찰자 결정 방법"
    assert units[1].text.startswith("가. 유효 입찰자 중")


def test_hwp_orphan_paragraph_text_is_not_dropped() -> None:
    from src.app.services.attachments import hwp

    encoded = (
        "가. 유효 입찰자 중 예정가격 이하 최저가 제시한 입찰자".encode("utf-16-le") + b"\r\x00"
    )
    records = [hwp.Record(tag_id=hwp.HWPTAG_PARA_TEXT, level=1, data=encoded)]

    units, *_ = hwp._records_to_units(records, 1, 0, 0)

    assert [unit.unit_type for unit in units] == ["para"]
    assert units[0].text.startswith("가. 유효 입찰자 중")
