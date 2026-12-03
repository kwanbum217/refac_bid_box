"""코파일럿 크레딧 수동 지급 스크립트.

결제 연동 전까지 관리자가 특정 회원에게 크레딧을 지급합니다. 기본은 dry-run
이며 `--execute` 를 붙여야 DB 에 씁니다. 설계 정본은
`docs/design/copilot_credit_plan_20261203.md` 3.2·7.3·8.3 입니다.

    uv run python scripts/copilot_grant_credits.py \
        --user-id 7 --units 10 \
        --memo "시범 고객 지급" --idempotency-key "grant-20261203-7-1" \
        --execute

같은 `--idempotency-key` 로 다시 실행하면 새 행을 만들지 않고 기존 행을
돌려줍니다. 지급 상한과 사유 필수 규칙은 서비스 `credits.grant` 가 그대로
검사합니다.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from src.app.core.db import SessionLocal
from src.app.services.copilot import credits


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="코파일럿 크레딧 수동 지급 (기본 dry-run)",
    )
    parser.add_argument("--user-id", type=int, required=True, help="크레딧을 받을 회원 ID")
    parser.add_argument("--units", type=int, required=True, help="지급 수량 (1~1000)")
    parser.add_argument("--memo", required=True, help="지급 사유")
    parser.add_argument(
        "--idempotency-key",
        required=True,
        help="중복 지급 방지 키. 같은 키 재실행은 기존 행을 돌려줍니다.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="실제로 DB 에 기록합니다. 없으면 dry-run 출력만 합니다.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    memo = (args.memo or "").strip()
    if not memo:
        parser.error("지급 사유는 필수입니다.")
    if args.units < 1:
        parser.error("지급 수량은 1 이상이어야 합니다.")

    if not args.execute:
        print("[dry-run] DB 를 바꾸지 않습니다.")
        print(f"user_id={args.user_id}")
        print(f"units={args.units}")
        print(f"memo={memo}")
        print(f"idempotency_key={args.idempotency_key}")
        print("실제로 지급하려면 --execute 를 붙여 다시 실행하십시오.")
        return 0

    session = SessionLocal()
    try:
        balance_before = credits.balance(session, args.user_id)
        result = credits.grant(
            session,
            user_id=args.user_id,
            amount=args.units,
            idempotency_key=args.idempotency_key,
            memo=memo,
            actor_user_id=None,
        )
        entry = result.entry
        if not result.ok or entry is None:
            print(f"오류: {result.reason}")
            return 1
        print(f"지급 완료: id={entry.id} duplicated={result.duplicated}")
        print(f"user_id={entry.user_id}")
        print(f"delta={entry.delta}")
        print(f"balance_before={balance_before}")
        print(f"balance={result.balance}")
    except ValueError as exc:
        print(f"오류: {exc}")
        return 1
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
