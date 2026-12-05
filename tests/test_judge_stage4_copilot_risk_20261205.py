"""판정 엔진 4단계 독소조항 플러그인 이동이 순수 이동인지 확인합니다.

기준 해시는 다음 명령으로 ``main`` 코드의 이동 전 함수에서 계산했습니다.

.. code-block:: console

   SECRET_KEY=01234567890123456789012345678901 PYTHONPATH=. uv run python - <<'PY'
   import hashlib
   import inspect

   from src.app.services.copilot import risk_scan

   names = [
       "_delay_penalty", "_per_mille_rate", "_compare", "_defect_liability",
       "_defect_months", "_period", "_without_dates", "_date_range_days", "_parse_date",
       "_unilateral_change", "_has_unilateral_change", "_performance_limit", "_amount_won",
       "_staff_replacement", "_unilateral_termination", "_payment_deduction",
       "_liability_shift", "_extra_compensation", "_has_legal_duty", "_industry_finding",
   ]
   for name in names:
       source = inspect.getsource(getattr(risk_scan, name))
       print(name, hashlib.sha256(source.encode()).hexdigest())
   PY
"""

from __future__ import annotations

import hashlib
import inspect

BASELINE_FUNCTION_SHA256 = {
    "_delay_penalty": "138c5c0ecfd7038350edaffbc1a38e7835a8941c95cac5b6cc431f35c369506f",
    "_per_mille_rate": "716b72c4878266cc6a763e56192ddfe5cde053a6486986a53ae07e0a9c25dd6c",
    "_compare": "554bf968e34c721fd865145c900ba298fa591527b7209a81ae843b686352bd1a",
    "_defect_liability": "e7ae4397fad8112e1de0e795352ee0a1a0ca1a79076d5bf83078e82aa3d4829c",
    "_defect_months": "d87999289d4159727ac240600c9f8ddc9935d71862c7e19084707a78463270ae",
    "_period": "55d417c3791573cb1c0f200b24820c4b0fd2a5c06639633669d6563541224db8",
    "_without_dates": "c8a60943923cc3477b43f9e6867465b0d06de1ae7dd37533ce23ebb20c307230",
    "_date_range_days": "a9345c10d2515aefb7a52c020eb5ea9a35a1dd4f7c396c30f6f7c004ab965652",
    "_parse_date": "8fba7ce8652c3b37ce49695b04dcda2f654480f6a90c02f2c8fc085d365b0dff",
    "_unilateral_change": "5962c0131ebde344f09d1ed221e654732598989f10ab289fa297e27201af3094",
    "_has_unilateral_change": "00f579374a2282c8fb8447af89cf7039a0d5081add8ff0f29f073ba833210143",
    "_performance_limit": "2a73f15e11ff776e0f06917ea6e9cef74110f9a19831b03e35946af2c374a357",
    "_amount_won": "c1bfaa8450e4499d2099551f327f10fb34d124a930355acfeb455a1277553ae0",
    "_staff_replacement": "4f620b5e129b3b5886e26749964a99cfe936b39f82fd3543087ad86ceb4ed9eb",
    "_unilateral_termination": "7b10f5b52171e42ae2370bc3726f23d3228b504ef87fe81412afbba9ad62ffbc",
    "_payment_deduction": "77348d0f328b8adbef70cc4987aad709a5a7afbbc1c5ca6f6ec65e303a71dc3c",
    "_liability_shift": "2bace5f094f77c9aa018d535c64ef04c66ed7e5c7ca04449965a54d5f23afef8",
    "_extra_compensation": "a9b99d51c66d02aec983616b875d525b7569b9e5727d224b93552468f23c4af3",
    "_has_legal_duty": "190d5da645cb4584b99a07c7c755f443eb0482f6ccf59060e9e3928c922b1224",
    "_industry_finding": "3c90c2bde67e83dc25c683c95c84139d8f8d6aa1468fed93728d8b81270bf197",
}


def test_clause_functions_are_re_exported_from_plugin_without_source_changes() -> None:
    from src.app.services.copilot import risk_scan
    from src.app.services.judge.plugins import copilot_risk

    for name, expected_sha256 in BASELINE_FUNCTION_SHA256.items():
        plugin_function = getattr(copilot_risk, name)
        legacy_function = getattr(risk_scan, name)

        assert plugin_function.__module__ == "src.app.services.judge.plugins.copilot_risk"
        assert legacy_function is plugin_function
        assert hashlib.sha256(inspect.getsource(plugin_function).encode()).hexdigest() == (
            expected_sha256
        )


def test_clause_specs_preserve_order_and_scope() -> None:
    from src.app.services.copilot.risk_scan import (
        DEFECT_LIABILITY,
        DELAY_PENALTY,
        EXTRA_COMPENSATION,
        LIABILITY_SHIFT,
        PAYMENT_DEDUCTION,
        PERFORMANCE_LIMIT,
        PERIOD,
        RULE_VERSION,
        STAFF_REPLACEMENT,
        UNILATERAL_CHANGE,
        UNILATERAL_TERMINATION,
    )
    from src.app.services.judge.plugins.copilot_risk import CLAUSE_SPECS
    from src.app.services.judge.types import RuleSpec

    expected = (
        (DELAY_PENALTY, "_delay_penalty", ()),
        (DEFECT_LIABILITY, "_defect_liability", ()),
        (PERIOD, "_period", ()),
        (UNILATERAL_CHANGE, "_unilateral_change", ()),
        (PERFORMANCE_LIMIT, "_performance_limit", ()),
        (STAFF_REPLACEMENT, "_staff_replacement", ("industry",)),
        (UNILATERAL_TERMINATION, "_unilateral_termination", ("industry",)),
        (PAYMENT_DEDUCTION, "_payment_deduction", ("industry",)),
        (LIABILITY_SHIFT, "_liability_shift", ("industry",)),
        (EXTRA_COMPENSATION, "_extra_compensation", ("industry",)),
    )

    assert len(CLAUSE_SPECS) == 10
    assert all(isinstance(spec, RuleSpec) for spec in CLAUSE_SPECS)
    assert (
        tuple((spec.rule_id, spec.predicate, spec.applies_to) for spec in CLAUSE_SPECS) == expected
    )
    assert all(spec.stage == 2 for spec in CLAUSE_SPECS)
    assert all(spec.scope == "segment" for spec in CLAUSE_SPECS)
    assert all(spec.conclusion == spec.rule_id for spec in CLAUSE_SPECS)
    assert all(spec.reason == "" for spec in CLAUSE_SPECS)
    assert all(spec.quote_policy == "sentence" for spec in CLAUSE_SPECS)
    assert all(spec.version == RULE_VERSION for spec in CLAUSE_SPECS)
    assert [spec.priority for spec in CLAUSE_SPECS] == sorted(
        (spec.priority for spec in CLAUSE_SPECS), reverse=True
    )


def test_clause_spec_table_preserves_representative_findings(monkeypatch) -> None:
    from decimal import Decimal

    from src.app.services.attachments.extract import TextUnit
    from src.app.services.copilot import risk_scan

    monkeypatch.setattr(risk_scan, "industry_clauses_enabled", lambda: True)
    baselines = {
        ("delay_penalty", "national", "service"): Decimal("5"),
        ("defect_liability", "national", "service"): Decimal("12"),
    }

    cases = (
        (
            "지체상금은 1천분의 10을 납부한다.",
            (
                "delay_penalty",
                Decimal("10"),
                "per_mille_per_day",
                Decimal("5"),
                "high",
                "통상 기준보다 높음",
            ),
        ),
        (
            "하자담보책임기간은 6개월로 한다.",
            ("defect_liability", Decimal("6"), "months", Decimal("12"), "info", "법정 기준 없음"),
        ),
        (
            "과업 변경에 대한 이의를 제기할 수 없다.",
            ("unilateral_change", None, "", None, "caution", "과업 변경 문구 존재"),
        ),
        (
            "인력 교체 요구에 즉시 응하여야 한다.",
            ("staff_replacement", None, "", None, "caution", "인력 교체 요구 문구 존재"),
        ),
        (
            "업체 귀책으로 대금을 감액한다.",
            ("payment_deduction", None, "", None, "caution", "대가 삭감 문구 존재"),
        ),
    )

    for text, expected in cases:
        findings = risk_scan.scan_risks(
            [TextUnit(unit_type="text", index=0, text=text)],
            contract_kind="service",
            contract_scope="national",
            baselines=baselines,
        )
        assert len(findings) == 1
        finding = findings[0]
        assert (
            finding.clause,
            finding.value,
            finding.unit,
            finding.baseline,
            finding.level,
            finding.message,
        ) == expected
        assert finding.quote == text
        assert finding.location == {"unit_type": "text", "index": 0}
