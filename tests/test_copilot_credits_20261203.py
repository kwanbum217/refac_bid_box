"""코파일럿 크레딧 원장 서비스 시험.

설계 정본: `docs/design/copilot_credit_plan_20261203.md` 2.1·3장·5장·7.1·8.1.

새 모듈·모델은 각 시험 안에서 `find_spec` 으로 찾고, 없으면 단언 실패로 끝냅니다.
그래야 기준 코드에서 수집 오류가 아니라 시험 실패로 드러납니다.

SQLite 임시 DB 만 씁니다. 운영 DB·MySQL·Redis·Docker 에 붙지 않습니다.
`SELECT ... FOR UPDATE` 는 SQLite 에서 무시되므로 잠금 자체는 단언하지 않고,
유일 제약 기반 이중 차감 방지를 단언합니다.
"""

from __future__ import annotations

import importlib
import importlib.util
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.app.core.db import Base

# 2026-12-03 03:00 UTC = KST 2026-12-03 12:00
NOW = datetime(2026, 12, 3, 3, 0, 0)
LATER = datetime(2026, 12, 3, 4, 0, 0)

NOTICE_A = "R26BK01000001"
NOTICE_B = "R26BK01000002"


def _load_module(dotted: str) -> Any:
    try:
        spec = importlib.util.find_spec(dotted)
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, f"{dotted} 모듈이 없습니다."
    return importlib.import_module(dotted)


def _credits() -> Any:
    return _load_module("src.app.services.copilot.credits")


def _models() -> tuple[Any, Any]:
    accounts = _load_module("src.app.models.accounts")
    copilot = _load_module("src.app.models.copilot")
    return accounts.CustomUser, copilot.BillingCreditLedger


class _Db:
    def __init__(self, tmp_path: Path) -> None:
        self.engine: Engine = create_engine(f"sqlite:///{tmp_path / 'credits.db'}")
        user_model, ledger_model = _models()
        Base.metadata.create_all(self.engine, tables=[user_model.__table__, ledger_model.__table__])
        self.session: Session = sessionmaker(bind=self.engine, expire_on_commit=False)()
        self.user_id = self._seed_user(user_model, "credit-user")
        self.ledger = ledger_model

    def _seed_user(self, user_model: Any, username: str) -> int:
        user = user_model(username=username, password="test-only")
        self.session.add(user)
        self.session.commit()
        return int(user.id)

    def count(self, kind: str | None = None) -> int:
        stmt = select(func.count()).select_from(self.ledger)
        if kind is not None:
            stmt = stmt.where(self.ledger.kind == kind)
        return int(self.session.scalar(stmt) or 0)

    def rows(self) -> list[Any]:
        stmt = select(self.ledger).order_by(self.ledger.id)
        return list(self.session.scalars(stmt))

    def close(self) -> None:
        self.session.close()
        self.engine.dispose()


@pytest.fixture
def db(tmp_path: Path) -> Any:
    database = _Db(tmp_path)
    try:
        yield database
    finally:
        database.close()


def test_balance_is_sum_of_deltas(db: Any) -> None:
    """지급 3, 차감 1, 환불 1 이면 잔액은 원장 합계 3 이다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=3,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    spent = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    assert spent.ok
    assert spent.entry is not None
    credits.refund(
        db.session,
        user_id=db.user_id,
        ledger_id=spent.entry.id,
        now=NOW,
    )

    assert credits.balance(db.session, db.user_id) == 3
    assert sum(row.delta for row in db.rows()) == 3
    assert (db.count("grant"), db.count("spend"), db.count("refund")) == (1, 1, 1)


def test_grant_is_idempotent(db: Any) -> None:
    """같은 멱등 키 지급 2회는 1행이고 두 번째는 duplicated 다."""
    credits = _credits()
    first = credits.grant(
        db.session,
        user_id=db.user_id,
        amount=5,
        idempotency_key="grant-dup",
        memo="시험 지급",
        now=NOW,
    )
    second = credits.grant(
        db.session,
        user_id=db.user_id,
        amount=5,
        idempotency_key="grant-dup",
        memo="시험 지급",
        now=NOW,
    )

    assert first.ok
    assert not first.duplicated
    assert second.ok
    assert second.duplicated
    assert db.count() == 1
    assert credits.balance(db.session, db.user_id) == 5


def test_spend_insufficient_leaves_no_row(db: Any) -> None:
    """잔액 0 에서 차감하면 거부하고 원장 행을 쓰지 않는다."""
    credits = _credits()
    result = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )

    assert not result.ok
    assert result.reason == credits.REASON_INSUFFICIENT_CREDITS
    assert result.balance == 0
    assert db.count() == 0


def test_spend_then_refund_restores_balance(db: Any) -> None:
    """차감 1 로 잔액이 0 이 되고 환불하면 1 로 돌아온다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=1,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    spent = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    assert spent.balance == 0
    assert db.count("spend") == 1

    refunded = credits.refund(
        db.session,
        user_id=db.user_id,
        ledger_id=spent.entry.id,
        now=NOW,
    )
    assert refunded.ok
    assert refunded.balance == 1
    assert db.count("refund") == 1


def test_refund_is_idempotent(db: Any) -> None:
    """같은 차감을 두 번 환불해도 환불 행은 1개다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=1,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    spent = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    credits.refund(db.session, user_id=db.user_id, ledger_id=spent.entry.id, now=NOW)
    second = credits.refund(db.session, user_id=db.user_id, ledger_id=spent.entry.id, now=NOW)

    assert second.duplicated
    assert db.count("refund") == 1
    assert credits.balance(db.session, db.user_id) == 1


def test_adjust_rejects_negative_balance(db: Any) -> None:
    """잔액 1 에서 -2 조정은 거부되고 조정 행이 남지 않는다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=1,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    result = credits.adjust(
        db.session,
        user_id=db.user_id,
        delta=-2,
        idempotency_key="adjust-1",
        memo="회수 시험",
        now=NOW,
    )

    assert not result.ok
    assert result.reason == credits.REASON_NEGATIVE_BALANCE
    assert result.balance == 1
    assert db.count("adjust") == 0


def test_adjust_recovers_granted_credits(db: Any) -> None:
    """음수 조정은 지급한 크레딧을 회수하고 1행을 남긴다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=5,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    result = credits.adjust(
        db.session,
        user_id=db.user_id,
        delta=-2,
        idempotency_key="adjust-1",
        memo="오지급 회수",
        now=NOW,
    )

    assert result.ok
    assert not result.duplicated
    assert result.balance == 3
    assert db.count("adjust") == 1
    assert db.rows()[-1].memo == "오지급 회수"


def test_active_spend_blocks_second_charge(db: Any) -> None:
    """같은 KST 달 같은 공고는 두 번 차감되지 않는다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=5,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    first = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    second = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=LATER,
    )

    assert first.ok
    assert not first.duplicated
    assert second.ok
    assert second.duplicated
    assert second.reason == credits.REASON_ALREADY_CHARGED
    assert db.count("spend") == 1
    assert credits.balance(db.session, db.user_id) == 4


def test_refunded_spend_allows_recharge(db: Any) -> None:
    """환불한 공고는 같은 달에 다시 차감할 수 있고 새 차감 행이 남는다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=5,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    first = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    credits.refund(db.session, user_id=db.user_id, ledger_id=first.entry.id, now=NOW)
    again = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=LATER,
    )

    assert again.ok
    assert not again.duplicated
    assert again.entry is not None
    assert again.entry.id != first.entry.id
    assert db.count("spend") == 2
    assert credits.balance(db.session, db.user_id) == 4


def test_same_notice_other_month_is_charged_again(db: Any) -> None:
    """같은 공고라도 다음 KST 달이면 다시 차감한다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=5,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    next_month = datetime(2027, 1, 2, 3, 0, 0)
    result = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=next_month,
    )

    assert result.ok
    assert not result.duplicated
    assert db.count("spend") == 2


def test_free_feature_spends_nothing(db: Any) -> None:
    """단가 0 인 기능은 원장에 쓰지 않고 허용한다."""
    credits = _credits()
    result = credits.spend(
        db.session,
        user_id=db.user_id,
        feature="summary",
        bid_ntce_no=NOTICE_B,
        bid_ntce_ord="000",
        now=NOW,
    )

    assert result.ok
    assert not result.duplicated
    assert result.reason == credits.REASON_NO_CHARGE
    assert db.count() == 0


def test_grant_rejects_amount_out_of_range(db: Any) -> None:
    """관리자 1회 지급은 1~상한이고 사유가 필수다(C-7)."""
    credits = _credits()
    with pytest.raises(ValueError):
        credits.grant(
            db.session,
            user_id=db.user_id,
            amount=0,
            idempotency_key="grant-zero",
            memo="시험 지급",
        )
    with pytest.raises(ValueError):
        credits.grant(
            db.session,
            user_id=db.user_id,
            amount=1001,
            idempotency_key="grant-over",
            memo="시험 지급",
        )
    with pytest.raises(ValueError):
        credits.grant(
            db.session,
            user_id=db.user_id,
            amount=1,
            idempotency_key="grant-no-memo",
            memo="   ",
        )
    assert db.count() == 0


def test_adjust_requires_memo_and_nonzero_delta(db: Any) -> None:
    """조정은 0 이 아닌 수량과 사유가 필요하다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=3,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    with pytest.raises(ValueError):
        credits.adjust(
            db.session,
            user_id=db.user_id,
            delta=0,
            idempotency_key="adjust-zero",
            memo="사유",
        )
    with pytest.raises(ValueError):
        credits.adjust(
            db.session,
            user_id=db.user_id,
            delta=1,
            idempotency_key="adjust-no-memo",
            memo=None,
        )
    assert db.count("adjust") == 0


def test_history_returns_recent_rows(db: Any) -> None:
    """내역은 최신순이며 조회 건수 상한을 지킨다."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=2,
        idempotency_key="grant-1",
        memo="시험 지급",
        now=NOW,
    )
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=3,
        idempotency_key="grant-2",
        memo="시험 지급",
        now=LATER,
    )

    rows = credits.history(db.session, db.user_id, limit=1)
    assert len(rows) == 1
    assert rows[0].delta == 3
    with pytest.raises(ValueError):
        credits.history(db.session, db.user_id, limit=0)


def test_duplicate_grant_returns_existing_entry(db: Any) -> None:
    """같은 키 중복 지급은 새 행 없이 기존 행을 돌려준다(관리자 응답 계약)."""
    credits = _credits()
    first = credits.grant(
        db.session,
        user_id=db.user_id,
        amount=2,
        idempotency_key="dup-grant",
        memo="시험 지급",
        now=NOW,
    )
    second = credits.grant(
        db.session,
        user_id=db.user_id,
        amount=2,
        idempotency_key="dup-grant",
        memo="시험 지급",
        now=NOW,
    )
    assert first.entry is not None
    assert second.duplicated is True
    assert second.entry is not None
    assert second.entry.id == first.entry.id
    assert db.count() == 1


def test_duplicate_adjust_returns_existing_entry(db: Any) -> None:
    """같은 키 중복 조정은 새 행 없이 기존 행을 돌려준다(관리자 응답 계약)."""
    credits = _credits()
    credits.grant(
        db.session,
        user_id=db.user_id,
        amount=3,
        idempotency_key="grant-for-adjust",
        memo="시험 지급",
        now=NOW,
    )
    first = credits.adjust(
        db.session,
        user_id=db.user_id,
        delta=-1,
        idempotency_key="dup-adjust",
        memo="시험 조정",
        now=NOW,
    )
    second = credits.adjust(
        db.session,
        user_id=db.user_id,
        delta=-1,
        idempotency_key="dup-adjust",
        memo="시험 조정",
        now=NOW,
    )
    assert first.entry is not None
    assert second.duplicated is True
    assert second.entry is not None
    assert second.entry.id == first.entry.id
    assert db.count("adjust") == 1
