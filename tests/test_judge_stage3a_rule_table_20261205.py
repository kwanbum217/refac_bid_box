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

BASELINE_RULE_TABLE_SHA256 = "858e988a6f88e2688c3b5924a4c640535540aebe80a65e9e17aad4dfe8046ec6"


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
