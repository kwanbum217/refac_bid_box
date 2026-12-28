#!/usr/bin/env python3
"""
scripts/orca_risk_tier.py

Orca 위험 등급 정책 모듈.
- Intent 의 쓰기 범위(scope) 기준으로 최소 위험 등급(floor)을 자동 판정
- Intent 에 적힌 risk 값이 floor보다 낮으면 거부
- Run 코디네이터 바인딩 검증
"""

from __future__ import annotations

import fnmatch
import subprocess  # nosec B404 - 고정 인자로만 외부 도구 호출
import sys
from pathlib import Path
from typing import Any

import yaml

# 정책 파일 경로
POLICY_PATH = Path(__file__).resolve().parent.parent / ".agents" / "policies" / "risk_tiers.yaml"


def load_policy() -> dict[str, Any]:
    """위험 등급 정책 YAML 을 로드합니다."""
    if not POLICY_PATH.exists():
        raise FileNotFoundError(f"정책 파일이 없습니다: {POLICY_PATH}")
    with POLICY_PATH.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _normalize_scope_folder(path_item: str) -> str | None:
    """scope 항목이 가리키는 폴더를 정규화합니다. 빈 항목이면 None."""
    text = path_item.strip()
    if not text:
        return None
    while text.startswith("./"):
        text = text[2:]
    if text in (".", ""):
        return ""
    if text.endswith("/**"):
        text = text[:-3]
    elif text.endswith("/*"):
        text = text[:-2]
    text = text.rstrip("/")
    if text in (".", ""):
        return ""
    return text


def _pattern_fixed_prefix(pattern: str) -> str:
    """패턴에서 첫 glob 문자 앞까지의 고정 부분을 돌려줍니다."""
    positions = [pattern.find(ch) for ch in "*?[" if ch in pattern]
    if not positions:
        return pattern
    return pattern[: min(positions)]


def tier_floor_from_scope(scope: list[str]) -> str:
    """
    Intent 의 쓰기 범위(scope) 리스트로부터 최소 위험 등급(floor)을 판정합니다.

    정책의 scope_tier_floor 목록을 순서대로 평가하여 첫 번째로 매칭되는 패턴의 tier 를 반환합니다.
    각 경로별로 판정한 뒤 가장 높은 tier 를 전체 floor 로 선택합니다.
    scope가 비어 있으면 'explore'를 반환합니다.

    Args:
        scope: Intent 의 scope 필드 (쓰기 범위 경로 리스트)

    Returns:
        최소 위험 등급: "explore" | "routine" | "core"
    """
    policy = load_policy()
    scope_tier_floor = policy.get("scope_tier_floor", [])

    # 쓰기 범위가 비어 있으면 explore
    if not scope:
        return "explore"

    # 각 경로에 대해 패턴 매칭 수행, 가장 높은 등급(가장 큰 숫자) 반환
    tier_order = policy.get("tier_order", {"explore": 1, "routine": 2, "core": 3})
    max_tier_value = 0
    max_tier_name = "explore"

    for path_item in scope:
        for entry in scope_tier_floor:
            pattern = entry.get("pattern", "")
            tier = entry.get("tier", "core")

            # 빈 패턴은 scope 비어있을 때만 매칭 (이미 위에서 처리)
            if not pattern:
                continue

            # fnmatch로 패턴 매칭
            if fnmatch.fnmatch(path_item, pattern) or fnmatch.fnmatch(
                path_item.rstrip("/"), pattern
            ):
                tier_value = tier_order.get(tier, 3)
                if tier_value > max_tier_value:
                    max_tier_value = tier_value
                    max_tier_name = tier
                break  # 정책 순서상 첫 매칭 패턴을 적용 (구체적 패턴 우선)

        scope_folder = _normalize_scope_folder(path_item)
        if scope_folder is None:
            continue
        for entry in scope_tier_floor:
            pattern = entry.get("pattern", "")
            tier = entry.get("tier", "core")
            if not pattern:
                continue
            fixed_prefix = _pattern_fixed_prefix(pattern)
            if not fixed_prefix:
                continue
            if scope_folder == "" or fixed_prefix.startswith(f"{scope_folder}/"):
                tier_value = tier_order.get(tier, 3)
                if tier_value > max_tier_value:
                    max_tier_value = tier_value
                    max_tier_name = tier

    return max_tier_name


def risk_to_tier(risk: str) -> str:
    """
    Intent 의 risk 문자열을 등급명으로 변환합니다.

    Args:
        risk: "low" | "medium" | "high"

    Returns:
        등급명: "explore" | "routine" | "core"
    """
    policy = load_policy()
    risk_map = policy.get("risk_to_tier", {"low": "explore", "medium": "routine", "high": "core"})
    return risk_map.get(risk.lower(), "routine")


def tier_value(tier: str) -> int:
    """
    등급명의 순서 값(숫자)을 반환합니다. 높을수록 위험함.

    Args:
        tier: "explore" | "routine" | "core"

    Returns:
        순서 값 (1, 2, 3)
    """
    policy = load_policy()
    return policy.get("tier_order", {"explore": 1, "routine": 2, "core": 3}).get(tier, 2)


def get_tier_policy(tier: str) -> dict[str, Any]:
    """등급명에 해당하는 정책 항목(approval_level, min_model_tier 등)을 반환합니다."""
    policy = load_policy()
    tiers = policy.get("tiers", [])
    if isinstance(tiers, list):
        for entry in tiers:
            if isinstance(entry, dict) and entry.get("name") == tier:
                return entry
    elif isinstance(tiers, dict):
        entry = tiers.get(tier)
        if isinstance(entry, dict):
            return entry
    return {}


def reject_below_floor(intent_risk: str, floor_tier: str) -> tuple[bool, str]:
    """
    Intent 의 risk 값이 바닥 등급(floor)보다 낮은지 검사합니다.

    Args:
        intent_risk: Intent 의 risk 필드 값 ("low", "medium", "high")
        floor_tier: scope로부터 판정된 최소 등급 ("explore", "routine", "core")

    Returns:
        (거부 여부, 사유 문자열)
        - 거부 시: (True, "거부 사유")
        - 통과 시: (False, "")
    """
    intent_tier = risk_to_tier(intent_risk)
    intent_val = tier_value(intent_tier)
    floor_val = tier_value(floor_tier)

    if intent_val < floor_val:
        return True, (
            f"Intent risk={intent_risk} ({intent_tier}) 가 쓰기 범위 기준 최소 등급 "
            f"{floor_tier} 보다 낮습니다. risk 를 상향 조정하거나 scope 를 축소하십시오."
        )
    return False, ""


def check_run_binding() -> tuple[bool, str]:
    """
    현재 코디네이터에 바인딩된 Run 이 존재하는지 검증합니다.

    Returns:
        (성공 여부, 메시지)
        - 성공 시: (True, run_id)
        - 실패 시: (False, 에러 메시지)
    """
    policy = load_policy()
    if not policy.get("run_binding_check", {}).get("enabled", True):
        return True, "run_binding_check_disabled"

    try:
        result = subprocess.run(  # nosec
            ["orca", "orchestration", "run-current", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            return False, policy.get("run_binding_check", {}).get(
                "error_message",
                "Run 바인딩 확인 실패: orca orchestration run-current 명령 오류",
            )

        import json

        data = json.loads(result.stdout)
        result_data = data.get("result") if isinstance(data.get("result"), dict) else {}
        run_obj = result_data.get("run") if isinstance(result_data.get("run"), dict) else {}
        run_id = (
            result_data.get("runId") or run_obj.get("id") or data.get("run_id") or data.get("id")
        )
        if not run_id:
            return False, policy.get("run_binding_check", {}).get(
                "error_message",
                "현재 코디네이터에 바인딩된 Run 이 없습니다. "
                "'orca orchestration run-use --id <run>' 로 Run 을 먼저 바인딩하십시오.",
            )

        return True, run_id

    except subprocess.TimeoutExpired:
        return False, "Run 바인딩 확인 타임아웃 (10초)"
    except Exception as e:
        if "JSONDecodeError" in type(e).__name__:
            return False, "Run 바인딩 응답 파싱 실패 (JSON 아님)"
        if isinstance(e, FileNotFoundError):
            return False, "orca CLI 를 찾을 수 없습니다. PATH 에 있는지 확인하십시오."
        return False, f"Run 바인딩 확인 중 예외 발생: {e}"


def validate_intent_risk_tier(
    intent: dict[str, Any], run_id: str | None = None
) -> tuple[bool, str, dict[str, Any]]:
    """
    Intent 의 위험 등급을 정책에 따라 종합 검증합니다.

    Args:
        intent: 파싱된 Intent 딕셔너리
        run_id: 명시적으로 전달된 Run ID. 기본 자리표시자(run_auto)가 아니면
            orca CLI 를 호출하지 않고 그 값을 바인딩으로 인정합니다.

    Returns:
        (통과 여부, 메시지, 상세 정보 dict)
        상세 정보: {
            "floor_tier": str,
            "intent_tier": str,
            "intent_risk": str,
            "scope": list[str],
            "run_binding": str,
            "exceptions_applied": list[str]
        }
    """
    scope = intent.get("scope", [])
    intent_risk = intent.get("risk", "medium")
    role = intent.get("role", "builder")

    # 예외 처리: 리뷰어는 항상 explore
    exceptions_applied = []
    if role == "reviewer":
        exceptions_applied.append("reviewer_role_explore")
        return (
            True,
            "리뷰어 역할은 explore 등급으로 처리",
            {
                "floor_tier": "explore",
                "intent_tier": "explore",
                "intent_risk": intent_risk,
                "scope": scope,
                "run_binding": "skipped_reviewer",
                "exceptions_applied": exceptions_applied,
            },
        )

    # 문서 전용 면제 예외
    tdd = intent.get("tdd", "")
    if tdd == "exempt(문서)" and all(fnmatch.fnmatch(p, "docs/**") for p in scope if p):
        exceptions_applied.append("docs_only_exempt")
        return (
            True,
            "문서 전용 면제 작업은 explore 등급 허용",
            {
                "floor_tier": "explore",
                "intent_tier": "explore",
                "intent_risk": intent_risk,
                "scope": scope,
                "run_binding": "skipped_docs_exempt",
                "exceptions_applied": exceptions_applied,
            },
        )

    # 1. 쓰기 범위 기준 최소 등급 판정
    floor_tier = tier_floor_from_scope(scope)

    # 2. Intent risk 가 floor 이상인지 검사
    rejected, reason = reject_below_floor(intent_risk, floor_tier)
    if rejected:
        return (
            False,
            reason,
            {
                "floor_tier": floor_tier,
                "intent_tier": risk_to_tier(intent_risk),
                "intent_risk": intent_risk,
                "scope": scope,
                "run_binding": "not_checked",
                "exceptions_applied": exceptions_applied,
            },
        )

    # 3. Run 코디네이터 바인딩 검증 (명시 run_id 는 subprocess 없이 격리)
    if run_id and run_id not in ("", "run_auto"):
        binding_ok, binding_msg = True, run_id
    else:
        binding_ok, binding_msg = check_run_binding()
    if not binding_ok:
        return (
            False,
            binding_msg,
            {
                "floor_tier": floor_tier,
                "intent_tier": risk_to_tier(intent_risk),
                "intent_risk": intent_risk,
                "scope": scope,
                "run_binding": binding_msg,
                "binding_failed": True,
                "exceptions_applied": exceptions_applied,
            },
        )

    return (
        True,
        "위험 등급 검증 통과",
        {
            "floor_tier": floor_tier,
            "intent_tier": risk_to_tier(intent_risk),
            "intent_risk": intent_risk,
            "scope": scope,
            "run_binding": binding_msg,
            "exceptions_applied": exceptions_applied,
        },
    )


def main() -> int:
    """CLI 진입점: Intent 파일 경로를 인자로 받아 검증 수행."""
    import argparse

    parser = argparse.ArgumentParser(description="Orca Intent 위험 등급 검증")
    parser.add_argument("intent_path", help="Intent YAML 파일 경로")
    parser.add_argument("--json", action="store_true", help="JSON 출력")
    args = parser.parse_args()

    intent_path = Path(args.intent_path)
    if not intent_path.exists():
        print(f"오류: 파일이 없습니다: {intent_path}", file=sys.stderr)
        return 2

    try:
        text = intent_path.read_text(encoding="utf-8")
        # 간단 파싱 (orca_taskctl.parse_intent 와 동일 로직 재사용 권장)
        # 여기서는 핵심 필드만 추출
        intent: dict[str, Any] = {"scope": [], "risk": "medium", "role": "builder", "tdd": ""}
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("scope:"):
                val = stripped[6:].strip()
                if val and val != "[]":
                    intent["scope"].append(val.strip("\"'"))
            elif (
                stripped.startswith("- ")
                and "scope" in intent
                and isinstance(intent["scope"], list)
            ):
                # scope 하위 항목
                val = stripped[2:].strip()
                if val:
                    intent["scope"].append(val.strip("\"'"))
            elif stripped.startswith("risk:"):
                intent["risk"] = stripped[5:].strip().strip("\"'")
            elif stripped.startswith("role:"):
                intent["role"] = stripped[5:].strip().strip("\"'")
            elif stripped.startswith("tdd:"):
                intent["tdd"] = stripped[4:].strip().strip("\"'")

        ok, msg, detail = validate_intent_risk_tier(intent)

        if args.json:
            import json

            print(
                json.dumps(
                    {"ok": ok, "message": msg, "detail": detail}, ensure_ascii=False, indent=2
                )
            )
        else:
            print(f"결과: {'통과' if ok else '거부'}")
            print(f"메시지: {msg}")
            for k, v in detail.items():
                print(f"  {k}: {v}")

        return 0 if ok else 1

    except Exception as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
