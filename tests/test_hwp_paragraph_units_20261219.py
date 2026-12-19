"""HWP 레코드 문단 단위 보존 회귀 시험(R25BK00788552 문단 29).

조사 결과 문단 29 는 HWP 추출과 엔진 입력에 모두 있었다. 보류로 남은 원인은
입찰유의서 보일러플레이트의 심사 문장이 R13 저가 낙찰 회복을 막은 것이었다.
판정 근거 문서만 R13 가드와 심사 예외를 검사하도록 고친다.
"""

from __future__ import annotations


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
