"""공고분석 보고서의 절별 문장과 맨 위 3줄 요약을 만듭니다.

계약 dict(notice_report_facts.v1)만 입력으로 받습니다. 절별 설명 문장과 3줄
요약 후보는 문장 틀로 결정론적으로 만들고, 소형 LLM 은 후보 번호 3개만
고릅니다. 최종 3줄은 고른 후보 문장 그대로 조립하므로 LLM 이 숫자를 쓰지
않습니다. LLM 경로는 보고서당 입력+출력 추정 토큰 120 을 넘지 못하며,
실패·잘못된 선택에서는 문장 틀 결과로 대체합니다. 이 모듈은 다른 보고서
모듈을 import 하지 않습니다.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

INPUT_TOKEN_CAP = 110
OUTPUT_TOKEN_CAP = 12
TOTAL_TOKEN_CAP = 120
# 구조화 출력은 JSON 한 줄이라 실제 사용량은 OUTPUT_TOKEN_CAP 아래지만, 소형
# 모델이 중간에 멈추지 않도록 생성 상한은 넉넉히 줍니다(실측 40 이면 충분).
STRUCTURED_OUTPUT_TOKENS = 40
MAX_LINE_CHARS = 50
SUMMARY_FACT_LIMIT = 6
MAX_FACT_CHARS = 20
CANDIDATE_MAX = 12

SYSTEM_PROMPT = "후보 번호 3개만: 2,5,9"

_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SELECTION_RE = re.compile(r"^\s*(\d{1,2})\s*,\s*(\d{1,2})\s*,\s*(\d{1,2})\s*$")


@dataclass(frozen=True)
class SummaryResult:
    """요약 결과와 사용한 추정 토큰 수입니다."""

    lines: list[str] = field(default_factory=list)
    source: str = "template"
    input_tokens_est: int = 0
    output_tokens_est: int = 0
    reason: str | None = None


def estimate_tokens(text: str) -> int:
    """한국어 1자=1토큰, 영숫자 4자=1토큰으로 보수 추정합니다."""
    if not text:
        return 0
    tokens = 0
    ascii_run = 0
    for char in text:
        if ord(char) < 128:
            ascii_run += 1
            continue
        tokens += (ascii_run + 3) // 4 + 1
        ascii_run = 0
    tokens += (ascii_run + 3) // 4
    return tokens


SECTION_LABELS = {
    "notice": "공고내용",
    "evaluation": "심사방법",
    "prediction": "AI 예측가",
    "distribution": "낙찰률 분포",
    "institution_history": "기관 낙찰 이력",
    "competition": "경쟁 현황",
    "risk": "독소조항",
}


def section_texts(facts: Mapping[str, Any]) -> dict[str, list[str]]:
    """절별 설명 문장을 문장 틀로 만듭니다. 숫자는 facts 값만 씁니다."""
    return {
        "notice": _notice_texts(facts),
        "evaluation": _evaluation_texts(facts),
        "prediction": _prediction_texts(facts),
        "distribution": _distribution_texts(facts),
        "institution_history": _institution_history_texts(facts),
        "competition": _competition_texts(facts),
        "risk": _risk_texts(facts),
        "limits": _limit_texts(facts),
    }


def summary_facts(facts: Mapping[str, Any]) -> list[str]:
    """요약 재료를 짧은 키=값 줄로 압축해 최대 6줄로 만듭니다."""
    lines: list[str] = []
    notice = _as_dict(facts.get("notice"))
    prediction = _as_dict(facts.get("prediction"))
    distribution = _as_dict(facts.get("distribution"))
    competition = _as_dict(facts.get("competition"))
    history = _as_dict(facts.get("institution_history"))
    missing = _as_dict(facts.get("missing"))

    def add(key: str, value: str) -> None:
        if value:
            lines.append(_clip(f"{key}={value}", MAX_FACT_CHARS * 2 + 8))

    if prediction:
        add("예측가", _plain_int(_as_int(prediction.get("ai_price"))))
        add("낙찰률", _fmt(_as_float(prediction.get("predicted_rate_percent"))))
        add("하한가", _plain_int(_as_int(prediction.get("lower_limit_price"))))
        add("기초", _plain_int(_as_int(prediction.get("base_amount"))))
        add("차이", _plain_int(_as_int(prediction.get("diff_amount"))))

    if distribution:
        band = _rate_range(
            _as_float(distribution.get("band_low_rate_percent")),
            _as_float(distribution.get("band_high_rate_percent")),
        )
        add("분포", band)
        add("표본", _plain_int(_as_int(distribution.get("sample_count"))))

    if history:
        points = history.get("points")
        first = _rate_at(points, 0)
        last = _last_rate(points)
        if first is not None and last is not None:
            add("기관", f"{_fmt(first)}~{_fmt(last)}")

    summary = _as_dict(competition.get("participant_summary"))
    if summary:
        add("경쟁", _fmt(_as_float(summary.get("mean"))))

    sajeong = _as_dict(competition.get("sajeong_range"))
    if sajeong:
        add(
            "사정률",
            _rate_range(
                _as_float(sajeong.get("low_percent")),
                _as_float(sajeong.get("high_percent")),
            ),
        )

    if notice:
        name = _text(notice.get("bid_ntce_nm")) or _text(notice.get("bid_ntce_no"))
        add("공고", _clip(name, MAX_FACT_CHARS))
        add(
            "수요기관",
            _clip(
                _text(notice.get("dminstt_nm")) or _text(notice.get("ntce_instt_nm")),
                MAX_FACT_CHARS,
            ),
        )

    if missing:
        reason = _text(next(iter(missing.values())))
        add("결측", _clip(reason, MAX_FACT_CHARS))

    if not lines:
        lines.append("자료=없음")
    return lines[:SUMMARY_FACT_LIMIT]


def summary_candidates(facts: Mapping[str, Any]) -> list[str]:
    """코드가 숫자를 채운 3줄 요약 후보 문장을 최대 12개 만듭니다."""
    return [sentence for _, sentence in _candidate_entries(facts)]


def _candidate_entries(facts: Mapping[str, Any]) -> list[tuple[str, str]]:
    """후보 문장과 LLM 이 고를 짧은 이름표를 우선순위 순서로 만듭니다."""
    entries: list[tuple[str, str]] = []

    def add(label: str, sentence: str) -> None:
        clipped = _clip(sentence, MAX_LINE_CHARS)
        if clipped and clipped not in {existing for _, existing in entries}:
            entries.append((label, clipped))

    notice = _as_dict(facts.get("notice"))
    prediction = _as_dict(facts.get("prediction"))
    distribution = _as_dict(facts.get("distribution"))
    competition = _as_dict(facts.get("competition"))
    history = _as_dict(facts.get("institution_history"))
    risk = _as_dict(facts.get("risk"))

    price = _as_int(prediction.get("ai_price")) if prediction else None
    rate = _as_float(prediction.get("predicted_rate_percent")) if prediction else None
    if price is not None:
        suffix = f"(낙찰률 {_fmt(rate)}%)" if rate is not None else ""
        add("예측가", f"AI 예측가는 {price:,}원{suffix}입니다.")
    diff = _as_int(prediction.get("diff_amount")) if prediction else None
    if diff is not None:
        direction = "높습니다" if diff >= 0 else "낮습니다"
        add("하한차", f"낙찰하한가보다 {abs(diff):,}원 {direction}.")
    diff_point = _as_float(prediction.get("diff_percent_point")) if prediction else None
    if diff_point is not None:
        direction = "높습니다" if diff_point >= 0 else "낮습니다"
        add("하한율", f"예측 낙찰률은 하한율보다 {_fmt(abs(diff_point))}%p {direction}.")
    low_price = _as_int(prediction.get("interval_low_price")) if prediction else None
    high_price = _as_int(prediction.get("interval_high_price")) if prediction else None
    if low_price is not None and high_price is not None:
        add("범위", f"낙찰 예상 범위는 {low_price:,}~{high_price:,}원입니다.")
    base = _as_int(prediction.get("base_amount")) if prediction else None
    if base is not None:
        add("기초가", f"기초금액은 {base:,}원입니다.")

    band_low = _as_float(distribution.get("band_low_rate_percent")) if distribution else None
    band_high = _as_float(distribution.get("band_high_rate_percent")) if distribution else None
    if band_low is not None and band_high is not None:
        # band_low/high 는 분포 분위의 첫·끝(5·95분위)입니다. 25~75분위만 중앙
        # 구간이므로 이 범위는 '대부분 구간(5~95분위)' 으로 부릅니다.
        add("분포중", f"낙찰률 대부분 구간(5~95분위)은 {_fmt(band_low)}~{_fmt(band_high)}%입니다.")
        if rate is not None:
            position = "하단" if rate < band_low else "상단" if rate > band_high else "안쪽"
            add("분포위", f"예측 낙찰률은 대부분 구간 {position}에 있습니다.")
    sample = _as_int(distribution.get("sample_count")) if distribution else None
    if sample is not None:
        add("표본", f"최근 표본 {sample}건을 기준으로 했습니다.")

    points = history.get("points") if history else None
    first = _rate_at(points, 0)
    last = _last_rate(points)
    if first is not None and last is not None:
        direction = "올랐습니다" if last >= first else "내렸습니다"
        add("추세", f"기관 낙찰률은 {_fmt(first)}%에서 {_fmt(last)}%로 {direction}.")

    summary = _as_dict(competition.get("participant_summary")) if competition else {}
    mean = _as_float(summary.get("mean")) if summary else None
    if mean is not None:
        add("경쟁", f"평균 참여자는 {_fmt(mean)}명입니다.")

    sajeong = _as_dict(competition.get("sajeong_range")) if competition else {}
    if sajeong:
        sajeong_low = _as_float(sajeong.get("low_percent"))
        sajeong_high = _as_float(sajeong.get("high_percent"))
        if sajeong_low is not None and sajeong_high is not None:
            add(
                "사정률",
                f"사정률 범위는 {_fmt(sajeong_low)}~{_fmt(sajeong_high)}%입니다.",
            )

    items = _risk_entries(risk)
    if items:
        high_count = sum(
            1 for item in items if isinstance(item, Mapping) and _text(item.get("level")) == "high"
        )
        add("독소", f"위험 수준 독소조항은 {high_count}건입니다.")

    years = _as_int(history.get("window_years")) if history else None
    if years is not None:
        add("기간", f"최근 {years}년 기관 실적을 반영했습니다.")

    missing = _as_dict(facts.get("missing"))
    if missing:
        add("결측", "일부 값은 자료 부족으로 비었습니다.")

    if notice:
        name = _text(notice.get("bid_ntce_nm"))
        if name:
            add("공고", f"{name} 공고입니다.")

    return entries[:CANDIDATE_MAX]


def _summary_prompt(fact_lines: list[str], entries: list[tuple[str, str]]) -> str:
    """압축 사실과 번호 붙은 후보 이름표로 사용자 프롬프트를 만듭니다."""
    fact_block = "\n".join(fact_lines)
    numbered = "\n".join(f"{index} {label}" for index, (label, _) in enumerate(entries, start=1))
    return f"사실\n{fact_block}\n후보\n{numbered}\n선택"


def template_summary(facts: Mapping[str, Any]) -> list[str]:
    """LLM 없이 만드는 3줄 요약입니다."""
    lines: list[str] = []
    prediction = _as_dict(facts.get("prediction"))
    distribution = _as_dict(facts.get("distribution"))
    history = _as_dict(facts.get("institution_history"))
    notice = _as_dict(facts.get("notice"))

    price = _as_int(prediction.get("ai_price")) if prediction else None
    rate = _as_float(prediction.get("predicted_rate_percent")) if prediction else None
    if price is not None:
        suffix = f", 낙찰률 {_fmt(rate)}%" if rate is not None else ""
        lines.append(f"AI 예측가 {price:,}원{suffix}입니다.")
        diff = _as_int(prediction.get("diff_amount"))
        lower = _as_int(prediction.get("lower_limit_price"))
        if diff is not None:
            direction = "높습니다" if diff >= 0 else "낮습니다"
            lines.append(f"낙찰하한가 대비 {abs(diff):,}원 {direction}.")
        elif lower is not None:
            lines.append(f"낙찰하한가는 {lower:,}원입니다.")
    else:
        name = _text(notice.get("bid_ntce_nm")) if notice else ""
        if name:
            lines.append(f"{name} 공고입니다.")

    sample = _as_int(distribution.get("sample_count")) if distribution else None
    band_low = _as_float(distribution.get("band_low_rate_percent")) if distribution else None
    band_high = _as_float(distribution.get("band_high_rate_percent")) if distribution else None
    if band_low is not None and band_high is not None and len(lines) < 3:
        line = f"낙찰률 대부분 구간(5~95분위)은 {_fmt(band_low)}~{_fmt(band_high)}%입니다."
        if sample is not None:
            with_sample = f"{line[:-1]} (표본 {sample}건)."
            if len(with_sample) <= MAX_LINE_CHARS:
                line = with_sample
        lines.append(line)
    elif history and len(lines) < 3:
        last = _last_rate(history.get("points"))
        if last is not None:
            lines.append(f"기관 최근 낙찰률은 {_fmt(last)}%입니다.")

    if len(lines) < 3:
        missing = _as_dict(facts.get("missing"))
        if missing and len(lines) < 3:
            lines.append(_missing_reason(facts, next(iter(missing))))
    extras = ["추가 요약 정보가 없습니다.", "보고서 본문의 절별 설명을 참고하십시오."]
    for extra in extras:
        if len(lines) >= 3:
            break
        lines.append(extra)

    return [_clip(line, MAX_LINE_CHARS) for line in lines[:3]]


def llm_summary(
    facts: Mapping[str, Any],
    backend: Any = None,
    *,
    max_total_tokens: int = TOTAL_TOKEN_CAP,
    timeout_s: float = 8.0,
) -> SummaryResult:
    """후보 번호 3개를 LLM 으로 고르고, 실패하면 문장 틀로 대체합니다."""
    template_lines = template_summary(facts)
    total_cap = max(1, int(max_total_tokens))
    input_budget = min(INPUT_TOKEN_CAP, max(1, total_cap - OUTPUT_TOKEN_CAP))

    entries = _candidate_entries(facts)
    fact_lines = summary_facts(facts)
    prompt = _summary_prompt(fact_lines, entries)
    input_est = estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(prompt)
    while fact_lines and input_est > input_budget:
        fact_lines = fact_lines[:-1]
        prompt = _summary_prompt(fact_lines, entries)
        input_est = estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(prompt)

    if backend is None:
        return _fallback(template_lines, input_est, "backend_unavailable")
    if len(entries) <= 3:
        return _fallback(template_lines, input_est, "too_few_candidates")
    if input_est + OUTPUT_TOKEN_CAP > total_cap:
        return _fallback(template_lines, input_est, "token_cap")

    messages = [{"role": "user", "content": prompt}]
    structured = getattr(backend, "generate_structured", None)
    use_structured = callable(structured)
    try:
        if use_structured:
            raw = _generate_structured_with_timeout(
                backend,
                SYSTEM_PROMPT,
                messages,
                _selection_schema(len(entries)),
                timeout_s,
                STRUCTURED_OUTPUT_TOKENS,
            )
        else:
            raw = _generate_with_timeout(
                backend, SYSTEM_PROMPT, messages, timeout_s, OUTPUT_TOKEN_CAP
            )
    except TimeoutError:
        return _fallback(template_lines, input_est, "timeout")
    except Exception:
        return _fallback(template_lines, input_est, "backend_error")

    indices = _parse_picks(raw) if use_structured else _parse_selection(raw)
    if indices is None:
        return _fallback(template_lines, input_est, "invalid_selection")
    if any(index < 1 or index > len(entries) for index in indices):
        return _fallback(template_lines, input_est, "invalid_selection")
    if len(set(indices)) != 3:
        return _fallback(template_lines, input_est, "invalid_selection")

    output_est = estimate_tokens(raw)
    if input_est + output_est > total_cap:
        return _fallback(template_lines, input_est, "token_cap")
    lines = [entries[index - 1][1] for index in indices]
    if _has_unknown_number(lines, fact_lines + [sentence for _, sentence in entries]):
        return _fallback(template_lines, input_est, "hallucinated_number")

    return SummaryResult(
        lines=lines,
        source="llm",
        input_tokens_est=input_est,
        output_tokens_est=output_est,
        reason=None,
    )


def _fallback(template_lines: list[str], input_est: int, reason: str) -> SummaryResult:
    return SummaryResult(
        lines=list(template_lines),
        source="template",
        input_tokens_est=input_est,
        output_tokens_est=0,
        reason=reason,
    )


def _selection_schema(candidate_count: int) -> dict[str, Any]:
    """후보 번호 3개를 고르는 JSON 스키마를 만듭니다.

    Ollama 의 `format` 에 그대로 넣는 값이므로 모델별 문법 확장 없이 표준 JSON
    스키마만 씁니다. 번호 상한은 그 호출의 실제 후보 수로 좁혀 범위 밖 선택을
    애초에 생성하지 않게 합니다.
    """
    maximum = max(1, int(candidate_count))
    return {
        "type": "object",
        "properties": {
            "picks": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": maximum},
                "minItems": 3,
                "maxItems": 3,
            }
        },
        "required": ["picks"],
    }


def _parse_picks(raw: str) -> list[int] | None:
    """구조화 출력의 `{"picks": [n, n, n]}` 을 번호 목록으로 풀어냅니다."""
    try:
        payload = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    picks = payload.get("picks")
    if not isinstance(picks, list) or len(picks) != 3:
        return None
    if any(isinstance(item, bool) or not isinstance(item, int) for item in picks):
        return None
    return [int(item) for item in picks]


def _generate_with_timeout(
    backend: Any,
    system_prompt: str,
    messages: list[dict[str, str]],
    timeout_s: float,
    max_tokens: int | None = None,
) -> str:
    """백엔드 호출에 시간과 생성 길이 상한을 둡니다. 만료 시 TimeoutError 를 냅니다."""

    def call() -> str:
        if max_tokens is None:
            return str(backend.generate(system_prompt, messages))
        try:
            return str(backend.generate(system_prompt, messages, max_tokens=max_tokens))
        except TypeError:
            return str(backend.generate(system_prompt, messages))

    return _run_with_timeout(call, timeout_s)


def _generate_structured_with_timeout(
    backend: Any,
    system_prompt: str,
    messages: list[dict[str, str]],
    schema: dict[str, Any],
    timeout_s: float,
    max_tokens: int | None = None,
) -> str:
    """스키마 고정 호출에도 같은 시간 상한을 둡니다."""

    def call() -> str:
        try:
            return str(
                backend.generate_structured(
                    system_prompt, messages, schema=schema, max_tokens=max_tokens
                )
            )
        except TypeError:
            return str(backend.generate_structured(system_prompt, messages, schema=schema))

    return _run_with_timeout(call, timeout_s)


def _run_with_timeout(call: Any, timeout_s: float) -> str:
    """한 번짜리 스레드에서 호출을 실행하고 만료 시 TimeoutError 를 냅니다."""
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(call)
    try:
        return str(future.result(timeout=timeout_s))
    except TimeoutError:
        future.cancel()
        raise
    except Exception:
        future.cancel()
        raise
    finally:
        executor.shutdown(wait=False)


def _plain_int(value: int | None) -> str:
    return "" if value is None else str(value)


def _rate_range(low: float | None, high: float | None) -> str:
    if low is None or high is None:
        return ""
    return f"{_fmt(low)}~{_fmt(high)}"


def _parse_selection(raw: str) -> list[int] | None:
    match = _SELECTION_RE.match(str(raw))
    if match is None:
        return None
    return [int(group) for group in match.groups()]


def _normalize_number(token: str) -> str:
    return re.sub(r"[,\s]", "", token)


def _has_unknown_number(lines: list[str], fact_lines: list[str]) -> bool:
    known = {
        _normalize_number(token)
        for fact_line in fact_lines
        for token in _NUMBER_RE.findall(fact_line)
    }
    for line in lines:
        for token in _NUMBER_RE.findall(line):
            if _normalize_number(token) not in known:
                return True
    return False


def _notice_texts(facts: Mapping[str, Any]) -> list[str]:
    notice = _as_dict(facts.get("notice"))
    if not notice:
        return [_missing_reason(facts, "notice")]
    lines: list[str] = []
    rows = notice.get("rows")
    if isinstance(rows, list):
        for row in rows[:3]:
            if not isinstance(row, Mapping):
                continue
            label = _text(row.get("label"))
            values = row.get("value_lines")
            if not label or not isinstance(values, list):
                continue
            joined = ", ".join(_text(value) for value in values if _text(value))
            if joined:
                lines.append(f"{label}{_josa(label, '은', '는')} {joined}입니다.")
    if not lines:
        name = _text(notice.get("bid_ntce_nm"))
        if name:
            lines.append(f"공고명은 {name}입니다.")
    return lines[:4] or [_missing_reason(facts, "notice")]


def _evaluation_texts(facts: Mapping[str, Any]) -> list[str]:
    evaluation = _as_dict(facts.get("evaluation"))
    if not evaluation:
        return [_missing_reason(facts, "evaluation")]
    lines: list[str] = []
    rule_name = _text(evaluation.get("rule_name"))
    rule_basis = _text(evaluation.get("rule_basis"))
    if rule_name:
        lines.append(f"심사 방식은 {rule_name}입니다.")
    if rule_basis:
        lines.append(f"판정 기준은 {rule_basis}입니다.")
    pass_score = _as_float(evaluation.get("pass_score"))
    if pass_score is not None:
        lines.append(f"통과 점수는 {_fmt(pass_score)}점입니다.")
    lower_rate = _as_float(evaluation.get("lower_limit_rate_percent"))
    if lower_rate is not None:
        lines.append(f"낙찰하한율은 {_fmt(lower_rate)}%입니다.")
    # 심사 메모(evaluation.notes)는 화면·PDF 가 따로 한 번만 찍으므로 여기서 붙이지 않습니다.
    # 두 곳에서 붙이면 같은 문장이 두 번 나오고 마침표도 두 번 붙습니다.
    return lines[:4] or [_missing_reason(facts, "evaluation")]


def _prediction_texts(facts: Mapping[str, Any]) -> list[str]:
    prediction = _as_dict(facts.get("prediction"))
    if not prediction:
        return [_missing_reason(facts, "prediction")]
    lines: list[str] = []
    price = _as_int(prediction.get("ai_price"))
    rate = _as_float(prediction.get("predicted_rate_percent"))
    diff = _as_int(prediction.get("diff_amount"))
    diff_point = _as_float(prediction.get("diff_percent_point"))
    if price is not None and rate is not None:
        if diff is not None and diff_point is not None:
            direction = "높습니다" if diff >= 0 else "낮습니다"
            sign = "+" if diff_point >= 0 else "-"
            lines.append(
                f"AI 예측가는 {price:,}원(예측 낙찰률 {_fmt(rate)}%)으로 "
                f"낙찰하한가보다 {abs(diff):,}원({sign}{_fmt(abs(diff_point))}%p) {direction}."
            )
        else:
            lines.append(f"AI 예측가는 {price:,}원(예측 낙찰률 {_fmt(rate)}%)입니다.")
    for key in (
        "unit_price_notice",
        "base_amount_notice",
        "floor_notice",
        "floor_interval_notice",
    ):
        notice = _text(prediction.get(key))
        if notice:
            lines.append(notice)
    low = _as_int(prediction.get("interval_low_price"))
    high = _as_int(prediction.get("interval_high_price"))
    if low is not None and high is not None:
        lines.append(f"낙찰 예상금액 범위는 {low:,}원에서 {high:,}원입니다.")
    lower_price = _as_int(prediction.get("lower_limit_price"))
    if lower_price is not None and len(lines) < 6:
        lines.append(f"낙찰하한가는 {lower_price:,}원입니다.")
    formula = _text(prediction.get("formula_text"))
    if formula and len(lines) < 6:
        lines.append(f"{formula}.")
    return lines[:6] or [_missing_reason(facts, "prediction")]


def _distribution_texts(facts: Mapping[str, Any]) -> list[str]:
    distribution = _as_dict(facts.get("distribution"))
    if not distribution:
        return [_missing_reason(facts, "distribution")]
    lines: list[str] = []
    scope_name = _text(distribution.get("scope_name"))
    window_days = _as_int(distribution.get("window_days"))
    if scope_name:
        prefix = f"최근 {window_days}일 " if window_days is not None else ""
        lines.append(f"분포 기준은 {prefix}{scope_name}입니다.")
    percentiles = distribution.get("quantile_percentiles")
    rates = distribution.get("quantile_rates_percent")
    if isinstance(percentiles, list) and isinstance(rates, list):
        picked: list[str] = []
        for target in (5, 50, 95):
            for index, percentile in enumerate(percentiles):
                if percentile == target and index < len(rates):
                    value = _as_float(rates[index])
                    if value is not None:
                        picked.append(f"{target}분위 {_fmt(value)}%")
                    break
        if picked:
            lines.append("낙찰률 분포는 " + ", ".join(picked) + "입니다.")
        central: dict[int, float] = {}
        for target in (25, 75):
            for index, percentile in enumerate(percentiles):
                if percentile == target and index < len(rates):
                    value = _as_float(rates[index])
                    if value is not None:
                        central[target] = value
                    break
        if len(central) == 2:
            lines.append(f"중앙 구간(25~75분위)은 {_fmt(central[25])}%~{_fmt(central[75])}%입니다.")
    band_low = _as_float(distribution.get("band_low_rate_percent"))
    band_high = _as_float(distribution.get("band_high_rate_percent"))
    sample = _as_int(distribution.get("sample_count"))
    if band_low is not None and band_high is not None:
        # band 값은 분위 배열의 양 끝(5·95분위)입니다. 25~75분위만 중앙 구간입니다.
        suffix = f"이며 표본은 {sample}건입니다." if sample is not None else "입니다."
        lines.append(f"낙찰률 대부분 구간(5~95분위)은 {_fmt(band_low)}%~{_fmt(band_high)}%{suffix}")
    return lines[:4] or [_missing_reason(facts, "distribution")]


def _institution_history_texts(facts: Mapping[str, Any]) -> list[str]:
    history = _as_dict(facts.get("institution_history"))
    if not history:
        return [_missing_reason(facts, "institution_history")]
    lines: list[str] = []
    name = _text(history.get("institution_name"))
    years = _as_int(history.get("window_years"))
    points = history.get("points")
    if name:
        prefix = f"최근 {years}년 " if years is not None else ""
        lines.append(f"{name}의 {prefix}낙찰 실적 추이입니다.")
    first = _rate_at(points, 0)
    last = _last_rate(points)
    if first is not None and last is not None:
        lines.append(f"낙찰률은 {_fmt(first)}%에서 {_fmt(last)}%로 이어졌습니다.")
    monthly = history.get("monthly")
    if len(lines) < 4 and isinstance(monthly, list) and monthly:
        last_month = monthly[-1]
        if isinstance(last_month, Mapping):
            month = _text(last_month.get("month"))
            median = _as_float(last_month.get("median_rate_percent"))
            count = _as_int(last_month.get("count"))
            if month and median is not None:
                suffix = f"(표본 {count}건)" if count is not None else ""
                lines.append(f"{month} 중앙 낙찰률은 {_fmt(median)}%{suffix}입니다.")
    lower = _as_float(history.get("lower_limit_rate_percent"))
    if lower is not None and len(lines) < 4:
        lines.append(f"기관 낙찰하한율은 {_fmt(lower)}%입니다.")
    return lines[:4] or [_missing_reason(facts, "institution_history")]


def _competition_texts(facts: Mapping[str, Any]) -> list[str]:
    competition = _as_dict(facts.get("competition"))
    if not competition:
        return [_missing_reason(facts, "competition")]
    lines: list[str] = []
    scope_name = _text(competition.get("scope_name"))
    summary = _as_dict(competition.get("participant_summary"))
    mean = _as_float(summary.get("mean")) if summary else None
    median = _as_float(summary.get("median")) if summary else None
    count = _as_int(summary.get("n")) if summary else None
    if mean is not None and median is not None:
        prefix = f"{scope_name} 기준 " if scope_name else ""
        suffix = f"(표본 {count}건)" if count is not None else ""
        lines.append(
            f"{prefix}참여자 수는 평균 {_fmt(mean)}명, 중앙 {_fmt(median)}명{suffix}입니다."
        )
    sajeong_low = None
    sajeong_high = None
    source_label = ""
    sajeong_range = _as_dict(competition.get("sajeong_range"))
    if sajeong_range:
        sajeong_low = _as_float(sajeong_range.get("low_percent"))
        sajeong_high = _as_float(sajeong_range.get("high_percent"))
        source = _text(sajeong_range.get("source"))
        source_label = {"measured": "실측", "theoretical": "이론"}.get(source, source)
    if sajeong_low is not None and sajeong_high is not None:
        suffix = f"({source_label})" if source_label else ""
        lines.append(f"사정률 범위는 {_fmt(sajeong_low)}%~{_fmt(sajeong_high)}%{suffix}입니다.")
    return lines[:4] or [_missing_reason(facts, "competition")]


def _risk_entries(risk: Mapping[str, Any]) -> list[Any]:
    """화면·PDF 표와 같은 독소조항 목록입니다. 계약 조건 정보는 세지 않습니다."""
    entries = risk.get("risk_findings", risk.get("items"))
    return list(entries) if isinstance(entries, list) else []


def _risk_texts(facts: Mapping[str, Any]) -> list[str]:
    risk = _as_dict(facts.get("risk"))
    if not risk:
        return [_missing_reason(facts, "risk")]
    items = _risk_entries(risk)
    lines: list[str] = []
    if not items and risk.get("empty_notice"):
        # 빈 이유는 화면·PDF 가 표 자리에 한 번만 적습니다.
        return lines
    if items:
        level_label = {"info": "참고", "warn": "주의", "high": "위험"}
        for item in items[:4]:
            if not isinstance(item, Mapping):
                continue
            label = _text(item.get("clause_label"))
            value = _text(item.get("value_text"))
            level = _text(item.get("level"))
            if label and value:
                label_text = level_label.get(level, level) or "참고"
                lines.append(f"{label}: {value} (수준 {label_text})")
    if not lines:
        version = _text(risk.get("rule_version"))
        prefix = f"{version} 기준으로 " if version else ""
        lines.append(f"위험 조항 점검 결과 {prefix}특이 항목이 없습니다.")
    return lines[:4]


def _limit_texts(facts: Mapping[str, Any]) -> list[str]:
    lines = ["예측값은 과거 낙찰 데이터 기반 통계 추정이므로 실제 낙찰가와 다를 수 있습니다."]
    missing = _as_dict(facts.get("missing"))
    if missing:
        lines.append("값이 비어 있는 절은 그 이유를 함께 적었습니다.")
    prediction = _as_dict(facts.get("prediction"))
    if prediction and bool(prediction.get("fallback_used")):
        lines.append("예측 모델 대체 경로가 사용되어 신뢰도가 낮습니다.")
    return lines[:3]


def _missing_reason(facts: Mapping[str, Any], key: str) -> str:
    missing = _as_dict(facts.get("missing"))
    reason = _text(missing.get(key))
    return reason or f"{SECTION_LABELS.get(key, '해당 절')} 자료가 없습니다."


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _fmt(value: float | None) -> str:
    if value is None:
        return ""
    if abs(value - round(value)) < 1e-9:
        return str(round(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _josa(word: str, with_batchim: str, without_batchim: str) -> str:
    if not word:
        return without_batchim
    code = ord(word[-1])
    if 0xAC00 <= code <= 0xD7A3:
        return with_batchim if (code - 0xAC00) % 28 != 0 else without_batchim
    return without_batchim


def _rate_at(points: Any, index: int) -> float | None:
    if not isinstance(points, list) or not points or index >= len(points):
        return None
    point = points[index]
    if not isinstance(point, Mapping):
        return None
    return _as_float(point.get("rate_percent"))


def _last_rate(points: Any) -> float | None:
    if not isinstance(points, list) or not points:
        return None
    return _rate_at(points, len(points) - 1)
