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

BASELINE_RULE_TABLE_SHA256 = "f08cd777231294c13dd57ae3e03a332f7394fbacf4fcc961596a48c05f314834"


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
