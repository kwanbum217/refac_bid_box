"""공고분석 보고서의 절별 문장과 맨 위 3줄 요약을 만듭니다.

계약 dict(notice_report_facts.v1)만 입력으로 받습니다. 절별 설명 문장은 문장
틀로 결정론적으로 만들고, 맨 위 3줄 요약만 소형 LLM 으로 다듬습니다. LLM
경로는 보고서당 입력+출력 추정 토큰 300 을 넘지 못하며, 실패·환각 숫자·긴
출력에서는 문장 틀 결과로 대체합니다. 이 모듈은 다른 보고서 모듈을 import
하지 않습니다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

INPUT_TOKEN_CAP = 220
OUTPUT_TOKEN_CAP = 80
MAX_LINE_CHARS = 50
SUMMARY_FACT_LIMIT = 8

SYSTEM_PROMPT = (
    "주어진 사실만으로 세 줄 요약을 씁니다. 줄당 50자 이내이며 사실에 없는 숫자는 쓰지 않습니다."
)

_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_BULLET_RE = re.compile(r"^[-*•]\s*")
_NUMBERING_RE = re.compile(r"^\d{1,2}[.)]\s*")

_SECTION_KEYS = (
    "notice",
    "evaluation",
    "prediction",
    "distribution",
    "institution_history",
    "competition",
    "risk",
    "limits",
)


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
    """요약 재료가 되는 사실 줄을 5~8줄, 줄당 60자 이하로 만듭니다."""
    lines: list[str] = []
    notice = _as_dict(facts.get("notice"))
    prediction = _as_dict(facts.get("prediction"))
    distribution = _as_dict(facts.get("distribution"))
    competition = _as_dict(facts.get("competition"))
    history = _as_dict(facts.get("institution_history"))

    if notice:
        name = _text(notice.get("bid_ntce_nm")) or _text(notice.get("bid_ntce_no"))
        if name:
            lines.append(_clip(f"공고명 {name}", 60))
        institution = _text(notice.get("dminstt_nm")) or _text(notice.get("ntce_instt_nm"))
        if institution:
            lines.append(_clip(f"수요기관 {institution}", 60))

    if prediction:
        price = _as_int(prediction.get("ai_price"))
        rate = _as_float(prediction.get("predicted_rate_percent"))
        if price is not None:
            suffix = f", 낙찰률 {_fmt(rate)}%" if rate is not None else ""
            lines.append(_clip(f"AI 예측가 {price:,}원{suffix}", 60))
        base = _as_int(prediction.get("base_amount"))
        if base is not None:
            lines.append(_clip(f"기초금액 {base:,}원", 60))
        lower = _as_int(prediction.get("lower_limit_price"))
        if lower is not None:
            lines.append(_clip(f"낙찰하한가 {lower:,}원", 60))

    if distribution:
        band_low = _as_float(distribution.get("band_low_rate_percent"))
        band_high = _as_float(distribution.get("band_high_rate_percent"))
        sample = _as_int(distribution.get("sample_count"))
        if band_low is not None and band_high is not None:
            lines.append(_clip(f"낙찰률 중앙 구간 {_fmt(band_low)}~{_fmt(band_high)}%", 60))
        if sample is not None:
            lines.append(_clip(f"표본 {sample}건", 60))

    if competition:
        summary = _as_dict(competition.get("participant_summary"))
        if summary:
            mean = _as_float(summary.get("mean"))
            if mean is not None:
                lines.append(_clip(f"평균 참여자 {_fmt(mean)}명", 60))

    if history:
        points = history.get("points")
        if isinstance(points, list) and points:
            last = _last_rate(points)
            if last is not None:
                years = _as_int(history.get("window_years"))
                prefix = f"최근 {years}년 " if years is not None else ""
                lines.append(_clip(f"{prefix}낙찰률 {_fmt(last)}%", 60))

    if len(lines) < 5:
        missing = _as_dict(facts.get("missing"))
        for key in _SECTION_KEYS:
            if len(lines) >= 5:
                break
            if key in missing and not _section_present(facts, key):
                lines.append(_clip(_missing_reason(facts, key), 60))

    if not lines:
        lines.append("요약할 값이 없습니다.")
    return lines[:SUMMARY_FACT_LIMIT]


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
        suffix = f" (표본 {sample}건)" if sample is not None else ""
        lines.append(f"낙찰률 중앙 구간은 {_fmt(band_low)}~{_fmt(band_high)}%입니다{suffix}.")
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
    max_total_tokens: int = 300,
    timeout_s: float = 8.0,
) -> SummaryResult:
    """맨 위 3줄 요약을 LLM 으로 다듬고, 실패하면 문장 틀로 대체합니다."""
    template_lines = template_summary(facts)
    template_est = estimate_tokens("\n".join(template_lines))

    total_cap = max(1, int(max_total_tokens))
    input_budget = min(INPUT_TOKEN_CAP, max(0, total_cap - template_est))
    fact_lines = summary_facts(facts)
    trimmed = list(fact_lines)
    while trimmed and _prompt_estimate(trimmed) > input_budget:
        if len(trimmed) == 1:
            trimmed[0] = _truncate_to_budget(
                trimmed[0], input_budget - estimate_tokens(SYSTEM_PROMPT)
            )
            if not trimmed[0]:
                trimmed = []
            break
        trimmed.pop()

    input_est = _prompt_estimate(trimmed)
    if backend is None:
        return SummaryResult(
            lines=list(template_lines),
            source="template",
            input_tokens_est=input_est,
            output_tokens_est=template_est,
            reason="backend_unavailable",
        )
    if not trimmed:
        return SummaryResult(
            lines=list(template_lines),
            source="template",
            input_tokens_est=input_est,
            output_tokens_est=template_est,
            reason="no_facts",
        )

    messages = [{"role": "user", "content": "사실:\n" + "\n".join(trimmed)}]
    try:
        raw = _generate_with_timeout(backend, SYSTEM_PROMPT, messages, timeout_s)
    except TimeoutError:
        return _fallback(template_lines, input_est, template_est, "timeout")
    except Exception:
        return _fallback(template_lines, input_est, template_est, "backend_error")

    lines = _parse_lines(raw)
    if len(lines) < 3:
        return _fallback(template_lines, input_est, template_est, "invalid_line_count")
    output_est = estimate_tokens("\n".join(lines))
    if output_est > OUTPUT_TOKEN_CAP:
        return _fallback(template_lines, input_est, template_est, "output_too_long")
    if input_est + output_est > total_cap:
        return _fallback(template_lines, input_est, template_est, "token_cap")
    if _has_unknown_number(lines, trimmed):
        return _fallback(template_lines, input_est, template_est, "hallucinated_number")

    return SummaryResult(
        lines=lines,
        source="llm",
        input_tokens_est=input_est,
        output_tokens_est=output_est,
        reason=None,
    )


def _fallback(
    template_lines: list[str], input_est: int, output_est: int, reason: str
) -> SummaryResult:
    return SummaryResult(
        lines=list(template_lines),
        source="template",
        input_tokens_est=input_est,
        output_tokens_est=output_est,
        reason=reason,
    )


def _generate_with_timeout(
    backend: Any, system_prompt: str, messages: list[dict[str, str]], timeout_s: float
) -> str:
    """백엔드 호출에 시간 상한을 둡니다. 만료 시 TimeoutError 를 냅니다."""
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(backend.generate, system_prompt, messages)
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


def _prompt_estimate(fact_lines: list[str]) -> int:
    return estimate_tokens(SYSTEM_PROMPT) + estimate_tokens("\n".join(fact_lines))


def _truncate_to_budget(text: str, budget: int) -> str:
    """추정 토큰이 budget 을 넘지 않도록 뒤를 자릅니다."""
    if budget <= 0:
        return ""
    candidate = text
    while candidate and estimate_tokens(candidate) > budget:
        candidate = candidate[:-1]
    return candidate.rstrip()


def _parse_lines(raw: str) -> list[str]:
    lines: list[str] = []
    for raw_line in str(raw).splitlines():
        line = raw_line.strip()
        line = _BULLET_RE.sub("", line)
        line = _NUMBERING_RE.sub("", line)
        line = line.replace("**", "").strip()
        if not line:
            continue
        lines.append(_clip(line, MAX_LINE_CHARS))
        if len(lines) == 3:
            break
    return lines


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
    notes = evaluation.get("notes")
    if len(lines) < 4 and isinstance(notes, list) and notes:
        note = _text(notes[0])
        if note:
            lines.append(f"{note}.")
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
    low = _as_int(prediction.get("interval_low_price"))
    high = _as_int(prediction.get("interval_high_price"))
    if low is not None and high is not None:
        lines.append(f"낙찰 예상금액 범위는 {low:,}원에서 {high:,}원입니다.")
    lower_price = _as_int(prediction.get("lower_limit_price"))
    if lower_price is not None and len(lines) < 4:
        lines.append(f"낙찰하한가는 {lower_price:,}원입니다.")
    formula = _text(prediction.get("formula_text"))
    if formula and len(lines) < 4:
        lines.append(f"{formula}.")
    return lines[:4] or [_missing_reason(facts, "prediction")]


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
    band_low = _as_float(distribution.get("band_low_rate_percent"))
    band_high = _as_float(distribution.get("band_high_rate_percent"))
    sample = _as_int(distribution.get("sample_count"))
    if band_low is not None and band_high is not None:
        suffix = f"이며 표본은 {sample}건입니다." if sample is not None else "입니다."
        lines.append(f"중앙 구간은 {_fmt(band_low)}%~{_fmt(band_high)}%{suffix}")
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


def _risk_texts(facts: Mapping[str, Any]) -> list[str]:
    risk = _as_dict(facts.get("risk"))
    if not risk:
        return [_missing_reason(facts, "risk")]
    items = risk.get("items")
    lines: list[str] = []
    if isinstance(items, list):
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
        lines.append("값이 없는 절의 사유는 missing 항목에 기록했습니다.")
    prediction = _as_dict(facts.get("prediction"))
    if prediction and bool(prediction.get("fallback_used")):
        lines.append("예측 모델 대체 경로가 사용되어 신뢰도가 낮습니다.")
    return lines[:3]


def _section_present(facts: Mapping[str, Any], key: str) -> bool:
    value = facts.get(key)
    if not isinstance(value, Mapping):
        return False
    return bool(value)


def _missing_reason(facts: Mapping[str, Any], key: str) -> str:
    missing = _as_dict(facts.get("missing"))
    reason = _text(missing.get(key))
    return reason or f"{key} 데이터가 없습니다."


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
