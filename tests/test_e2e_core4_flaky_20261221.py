"""core4 여정 시험 불안정 회귀 시험.

다른 e2e 파일(test_ssr_bids)이 세션 범위 격리 SQLite 의 공유 사용자 자격 행을
남긴 채 끝나면, 같은 xdist worker 에서 이어 도는 core4 시드 복구 시험이
UNIQUE 제약으로 깨진다. 공유 e2e_test_user fixture 가 시험 사이에 사용자
자격·면허 행을 초기화하는지 두 시험의 연속 실행으로 고정한다.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from tests.e2e import conftest as _e2e_conftest

e2e_db_engine = _e2e_conftest.e2e_db_engine
e2e_session_factory = _e2e_conftest.e2e_session_factory
e2e_db_session = _e2e_conftest.e2e_db_session
e2e_test_user = _e2e_conftest.e2e_test_user


def test_leftover_qualification_state_from_previous_e2e_file(
    e2e_db_session: Session, e2e_test_user: dict
) -> None:
    """test_ssr_bids 가 남기는 자격·면허 잔여 상태를 그대로 재현한다."""
    from src.app.models.company_profiles import AccountQualificationFact
    from src.app.models.copilot import AccountHeldLicense

    user_id = e2e_test_user["id"]
    e2e_db_session.add(AccountQualificationFact(user_id=user_id, credit_grade="BBB+"))
    e2e_db_session.add(
        AccountHeldLicense(user_id=user_id, license_code="9999", license_name="잔여 면허")
    )
    e2e_db_session.commit()


def test_core4_seed_restore_passes_after_leftover_state(
    e2e_db_session: Session, e2e_test_user: dict
) -> None:
    """잔여 행이 있어도 다음 e2e 시험은 깨끗한 사용자 자격 상태로 시작한다."""
    from src.app.models.company_profiles import AccountQualificationFact
    from src.app.models.copilot import AccountHeldLicense
    from tests.e2e.test_core4_journey import (
        test_core4_journey_seed_restores_state_after_teardown,
    )

    user_id = e2e_test_user["id"]
    e2e_db_session.expire_all()
    assert e2e_db_session.query(AccountQualificationFact).filter_by(user_id=user_id).count() == 0
    assert e2e_db_session.query(AccountHeldLicense).filter_by(user_id=user_id).count() == 0

    test_core4_journey_seed_restores_state_after_teardown(e2e_db_session, e2e_test_user)
