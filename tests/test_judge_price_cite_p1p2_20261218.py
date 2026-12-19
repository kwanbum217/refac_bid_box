import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

_TARGET_NOTICES = (
    "R26BK01321469",
    "R26BK01341531",
    "R26BK01435289",
    "R26BK01443496",
    "R26BK01680099",
    "R26BK01726855",
    "R26BK01759021",
    "R26BK01777186",
    "R26BK01878250",
)


def _judge(text: str):
    return judge_notice_texts([TextSegment(file_name="공고문.txt", location="1", text=text)])


@pytest.mark.parametrize(
    ("notice_id", "text"),
    tuple(
        zip(
            _TARGET_NOTICES,
            (
                "예정가격 이하로서 최저가격으로 입찰한 자 순서대로 적격 여부를 심사합니다.",
                "예정가격 이하 최저가격 입찰자 순으로 적격심사를 실시하여 낙찰자를 결정합니다.",
                "예정가격 이하로 입찰한 최저가격 업체부터 적격 여부를 심사합니다.",
                "최저가격으로 입찰한 자의 순서에 따라 적격심사를 진행합니다.",
                "예정가격 이하 최저가 입찰자 순서대로 적격심사를 하여 낙찰자를 정합니다.",
                "최저가격 입찰자부터 적격 여부를 심사하여 낙찰자를 결정합니다.",
                "예정가격 이하 최저가격으로 제출한 자 순서대로 적격심사를 실시합니다.",
                "최저가로 입찰한 업체 순서대로 적격심사를 통하여 낙찰자를 선정합니다.",
                "예정가격 이하 최저가격 입찰자를 대상으로 적격 여부를 심사합니다.",
            ),
            strict=True,
        )
    ),
)
def test_eligible_screening_sentence_does_not_confirm_price_only(notice_id, text):
    verdict = _judge(text)

    assert not (verdict.verdict == "not_qualification" and verdict.reason == "price_only")


def test_heading_line_and_lowest_price_line_do_not_form_price_only_guard():
    verdict = _judge(
        "3. 낙찰자 결정 및 적격심사 방법\n"
        "낙찰하한율은 88% 이상 최저가로 입찰한 자를 낙찰자로 결정합니다."
    )

    assert verdict.verdict == "not_qualification"
    assert "낙찰하한율" in (verdict.quote or "")


def test_soft_wrapped_lowest_price_and_screening_sentence_keeps_guard():
    verdict = _judge(
        "가. 낙찰자는 예정가격 이하로서 낙찰하한율(87.995%) 이상 최저가격으로 입찰한 자의\n"
        "순으로 「조달청 일반용역 적격심사 세부기준」에서 정하는 바에 따라 결정합니다."
    )

    assert verdict.reason != "price_only"


def test_registered_limited_lowest_price_keeps_price_only_even_with_screening_sentence():
    verdict = judge_notice_texts(
        [
            TextSegment(
                file_name="공고문.txt",
                location="1",
                text="예정가격 이하로서 최저가격으로 입찰한 자 순서대로 적격 여부를 심사하여 결정합니다.",
            )
        ],
        registration_method_name="제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
    )

    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "price_only"


def test_true_lowest_price_without_qualification_context_remains_price_only():
    verdict = _judge("예정가격 이하 최저가격으로 입찰한 자를 낙찰자로 결정합니다.")

    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "price_only"


@pytest.mark.parametrize(
    "text",
    [
        "최저가격으로 낙찰자를 선정합니다. 제출 서류는 별표와 같습니다.",
        "본 입찰은 최저가 낙찰 방식입니다. 제출 서류는 별표 1과 같습니다.",
    ],
)
def test_unrelated_annex_mention_does_not_suppress_price_only(text):
    verdict = _judge(text)

    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "price_only"


def test_standard_quoted_only_for_adoption_is_not_selected():
    text = (
        "인천광역시 일반용역 적격심사 세부기준을 적용한다. "
        "이 기준은 인천광역시가 정하는 기준이다. "
        "「지방자치단체 입찰시 낙찰자 결정기준」(행정안전부 예규 제488호)을 준용한다. "
        "입찰은 해당 기준에 따라 낙찰자를 결정한다."
    )
    verdict = _judge(text)

    assert verdict.standard_issuer != "행정안전부"
    assert verdict.rule_key != "SERVC_LOCAL_MOIS_TECH_20250701_1E_2E"
