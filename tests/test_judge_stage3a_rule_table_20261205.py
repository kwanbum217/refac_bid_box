"""판정 엔진 3a의 선언적 규칙 표 이관이 기존 규칙 값을 보존하는지 확인한다.

기준 해시는 다음 명령으로 ``main`` 코드의 이관 전 표에서 계산했다.

.. code-block:: console

   rm -rf /tmp/judge-stage3a-main
   mkdir -p /tmp/judge-stage3a-main
   git archive main src | tar -x -C /tmp/judge-stage3a-main
   PYTHONPATH=/tmp/judge-stage3a-main python3 - <<'PY'
   import dataclasses
   import hashlib
   import json

   from src.app.services.method_reclass_rules import PATTERN_RULES, STANDARD_RULES

   payload = [
       [dataclasses.asdict(rule) for rule in STANDARD_RULES],
       [dataclasses.asdict(rule) for rule in PATTERN_RULES],
   ]
   raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
   print(hashlib.sha256(raw).hexdigest())
   PY
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re

BASELINE_RULE_TABLE_SHA256 = "7e10409dbcce7e704d036530dffc91ed49bfb6fc94534bb812115e1427fec8d7"


def _serialize_rule_tables() -> bytes:
    from src.app.services.method_reclass_rules import PATTERN_RULES, STANDARD_RULES

    payload = [
        [dataclasses.asdict(rule) for rule in STANDARD_RULES],
        [dataclasses.asdict(rule) for rule in PATTERN_RULES],
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def test_round_trip_rule_tables_match_pre_migration_values() -> None:
    digest = hashlib.sha256(_serialize_rule_tables()).hexdigest()
    assert digest == BASELINE_RULE_TABLE_SHA256


def test_institution_rank_rule_stays_out_of_reclass_rule_tables() -> None:
    """주택관리공단 순위별 가격점수 기관 규칙은 3a 판정 표에 들어가지 않습니다.

    기관 자체 기준은 인용 문맥으로 기관 레지스트리에서 고르고, 판정 문구 표
    (STANDARD_RULES·PATTERN_RULES)에는 넣지 않습니다. 이 시험이 없으면 새 기관 규칙을
    판정 표에 복제해 위 지문(BASELINE_RULE_TABLE_SHA256)이 조용히 깨집니다.
    """
    from src.app.services import evaluation_rules_institution as registry
    from src.app.services.method_reclass_rules import PATTERN_RULES, STANDARD_RULES

    rule_id = getattr(registry, "KOHOM_RANK_RULE_ID", "")
    standard_keys = {rule.rule_key for rule in STANDARD_RULES if rule.rule_key}
    pattern_ids = {rule.rule_id for rule in PATTERN_RULES}
    assert rule_id
    assert rule_id not in standard_keys
    assert rule_id not in pattern_ids
    assert any(
        rule.rule_id == rule_id for rule in registry.QUALIFICATION_STANDARD_INSTITUTION_RULES
    )


def test_local_seoul_waste_rules_stay_out_of_judge_tables() -> None:
    """서울 폐기물처리용역 두 산식은 인용 전용 표에만 있고 판정 표는 그대로다."""
    from src.app.services.evaluation_rules import LOCAL_RULES
    from src.app.services.evaluation_rules_local import SEOUL_WASTE_RULES
    from src.app.services.method_reclass_rules import PATTERN_RULES, STANDARD_RULES

    local_ids = {rule.rule_id for rule in LOCAL_RULES}
    citation_ids = {rule.rule_id for rule in SEOUL_WASTE_RULES}
    assert citation_ids == {
        "SERVC_LOCAL_SEOUL_20210106_ATTACH_01",
        "SERVC_LOCAL_SEOUL_20210106_ATTACH_01_HOUSEHOLD",
    }
    assert not citation_ids & local_ids
    table_ids = {rule.rule_id for rule in PATTERN_RULES} | {rule.key for rule in STANDARD_RULES}
    assert "SERVC_LOCAL_SEOUL_20210106_ATTACH_01" not in table_ids
    assert "SERVC_LOCAL_SEOUL_20210106_ATTACH_01_HOUSEHOLD" not in table_ids


def test_stated_basis_context_patterns_stay_out_of_rule_specs() -> None:
    """인용 문장 문맥과 금액 구간 표시는 판정 규칙 표에 새 규칙으로 넣지 않습니다."""
    from src.app.services.judge.plugins import method_reclass
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS, STANDARD_SPECS

    assert hasattr(method_reclass, "LOCAL_STANDARD_DECISION_CONTEXT")
    spec_patterns = {spec.match for spec in (*STANDARD_SPECS, *PATTERN_SPECS) if spec.match}
    for name in (
        "LOCAL_STANDARD_DECISION_CONTEXT",
        "STATED_PRICE_BAND_PRIMARY",
        "STATED_PRICE_BAND_FALLBACK",
    ):
        pattern = getattr(method_reclass, name, None)
        assert pattern is not None
        assert pattern.pattern not in spec_patterns


def test_rule_spec_tables_are_complete_and_valid() -> None:
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS, STANDARD_SPECS
    from src.app.services.judge.types import RuleSpec
    from src.app.services.method_reclass_rules import RULE_VERSION

    specs = (*STANDARD_SPECS, *PATTERN_SPECS)
    assert specs
    assert all(isinstance(spec, RuleSpec) for spec in specs)
    assert all(spec.version == RULE_VERSION for spec in specs)

    rule_ids = [spec.rule_id for spec in specs]
    assert len(rule_ids) == len(set(rule_ids))

    assert all(spec.match is not None for spec in specs)
    for spec in specs:
        assert spec.match is not None
        re.compile(spec.match)


def test_bare_citation_rules_are_declared_institution_rules() -> None:
    """기관명 없는 발췌본 인용에 키를 줄 수 있는 규칙은 값이 갖춰진 INSTITUTION 규칙뿐이다.

    2026-12-14 에 판정 경로에 발췌본 인용 대조(`_institution_bare_citation_rule_key`)를
    더했습니다. 그 경로는 인쇄 배점·산식·통과점수·낙찰하한율을 규칙 구간 값과 맞세우므로,
    `bare_citation=True` 규칙은 기관 범위·구간·인쇄 하한율을 모두 갖춰야 합니다. 선언 규칙이
    늘어나면 이 시험이 먼저 드러냅니다.
    """
    from src.app.services.evaluation_rules_core import RULE_SCOPE_INSTITUTION
    from src.app.services.evaluation_rules_institution import (
        CORE4_CITATION_INSTITUTION_RULES,
        INSTITUTION_RULES,
    )

    registry_rules = (*INSTITUTION_RULES, *CORE4_CITATION_INSTITUTION_RULES)
    declared = [rule for rule in registry_rules if getattr(rule, "bare_citation", False)]
    assert [rule.rule_id for rule in declared] == ["SERVC_INST_KAC_20260302_FACILITY"]
    for rule in declared:
        assert rule.institution_scope == RULE_SCOPE_INSTITUTION
        assert rule.institution_code or rule.institution_name
        assert rule.price_bands
        assert rule.threshold_bands
        for band in rule.price_bands:
            assert band.lwlt_rate is not None
            assert band.base_rate is not None
            assert band.multiplier is not None
        assert rule.effective_date
