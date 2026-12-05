"""판정 엔진 골격.

설계 정본 4.4절의 판정 순서를 고정합니다. 이 순서 자체가 동작이므로 이관 시
바꾸지 않습니다. 영역 의미(분기 순서, 값 추출, 기준 비교)는 `DomainPlugin` 구현에
남기고, 이 모듈은 자료형과 순서만 소유합니다.

    segment -> stage 1 후보 -> stage 2 결론 -> 최종 선택 -> stage 3 회복 -> 조립
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .types import DomainPlugin, Finding, Hit, JudgeEngine, RuleSpec, Segment, TextUnit, Verdict

DEFAULT_UNDETERMINED = "undetermined"
QUOTE_POLICY_NONE = "none"
QUOTE_POLICY_GRADED = "graded"


class RuleTable:
    """규칙 표 조회. 규칙은 데이터이고 이 클래스는 단계별 조회만 합니다."""

    def __init__(self, rules: Sequence[RuleSpec]) -> None:
        self._rules = tuple(rules)
        self._stages: dict[int, tuple[RuleSpec, ...]] = {}
        for rule in self._rules:
            self._stages[rule.stage] = (*self._stages.get(rule.stage, ()), rule)

    @property
    def rules(self) -> tuple[RuleSpec, ...]:
        return self._rules

    @property
    def version(self) -> str:
        return next((rule.version for rule in self._rules if rule.version), "")

    def stage(self, stage: int) -> tuple[RuleSpec, ...]:
        return self._stages.get(stage, ())


class SkeletonEngine:
    """`DomainPlugin` 만 호출하는 공통 판정 골격."""

    def __init__(
        self,
        plugin: DomainPlugin,
        rules: Sequence[RuleSpec],
        *,
        undetermined: str = DEFAULT_UNDETERMINED,
    ) -> None:
        self._plugin = plugin
        self._table = RuleTable(rules)
        self._undetermined = undetermined

    @property
    def plugin(self) -> DomainPlugin:
        return self._plugin

    def judge(self, units: Sequence[TextUnit], *, context: Mapping[str, Any]) -> Verdict:
        segments = tuple(self._plugin.segment(units))
        candidates = self._collect(segments, self._table.stage(1))
        conclusions = [
            hit
            for hit in self._collect(segments, self._table.stage(2))
            if not self._guarded(segments, hit)
        ]
        verdict, evidence = self._select(conclusions)

        if verdict == self._undetermined:
            stage3_verdict, stage3_evidence = self._select(
                self._collect(segments, self._table.stage(3))
            )
            if stage3_verdict != self._undetermined:
                verdict, evidence = stage3_verdict, stage3_evidence
            recovered = self._plugin.recover(segments, context)
            if recovered is not None:
                return recovered

        findings = tuple(
            self._finding(segments[hit.segment_index], hit, context) for hit in conclusions
        )
        return Verdict(
            verdict=verdict,
            reason=evidence.reason if evidence is not None else "",
            hits=(*candidates, *conclusions),
            findings=findings,
            evidence=evidence,
            version=self._table.version or self._plugin.rule_version,
        )

    def _collect(self, segments: Sequence[Segment], rules: Sequence[RuleSpec]) -> list[Hit]:
        hits: list[Hit] = []
        for rule in rules:
            for index, segment in enumerate(segments):
                if rule.applies_to and segment.document_kind not in rule.applies_to:
                    continue
                for start, end in self._plugin.detect(segment, rule):
                    hits.append(
                        Hit(
                            rule_id=rule.rule_id,
                            segment_index=index,
                            start=start,
                            end=end,
                            weight=rule.priority,
                            conclusion=rule.conclusion,
                            reason=rule.reason,
                        )
                    )
        return hits

    def _guarded(self, segments: Sequence[Segment], hit: Hit) -> bool:
        rule = self._rule(hit.rule_id)
        if rule is None or rule.guard is None:
            return False
        return self._plugin.guard(segments[hit.segment_index], (hit.start, hit.end), rule.guard)

    def _select(self, hits: Sequence[Hit]) -> tuple[str, Hit | None]:
        if not hits:
            return self._undetermined, None
        best = max(enumerate(hits), key=lambda item: (item[1].weight, -item[0]))[1]
        return best.conclusion, best

    def _rule(self, rule_id: str) -> RuleSpec | None:
        return next((rule for rule in self._table.rules if rule.rule_id == rule_id), None)

    def _finding(self, segment: Segment, hit: Hit, context: Mapping[str, Any]) -> Finding:
        rule = self._rule(hit.rule_id)
        span = (hit.start, hit.end)
        policy = rule.quote_policy if rule is not None else QUOTE_POLICY_NONE
        quote_basis: str | None = None
        if policy == QUOTE_POLICY_GRADED:
            _grade, quote_basis = self._plugin.grade_quote(segment, span, hit.conclusion)
        elif policy == QUOTE_POLICY_NONE:
            quote_basis = None
        else:
            quote_basis = policy
        params: Mapping[str, Any] = rule.params if rule is not None else {}
        finding = Finding(
            key=hit.rule_id,
            value=self._plugin.extract(segment, span),
            unit=str(params.get("unit", "")),
            baseline=params.get("baseline"),
            level=hit.conclusion,
            location={"segment_index": hit.segment_index, "start": hit.start, "end": hit.end},
            quote=segment.display[hit.start : hit.end],
            quote_basis=quote_basis,
            rule_id=hit.rule_id,
        )
        return self._plugin.compare(finding, context)


__all__ = [
    "DEFAULT_UNDETERMINED",
    "JudgeEngine",
    "RuleTable",
    "SkeletonEngine",
]
