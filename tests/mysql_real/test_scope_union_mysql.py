"""합치는 질의(UNION ALL)가 실제 MySQL 8 에서 콜레이션 충돌 없이 동작하는지 확인합니다.

SQLite 로는 `CAST(JSON AS CHAR)` 에 연결 기본 콜레이션이 붙는 MySQL 고유 결함
(1271 Illegal mix of collations)을 재현할 수 없습니다. 운영 테이블 정의를 복제한
전용 스키마의 MySQL 에서 `load_notice_scope_bulk` 를 직접 실행합니다.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from src.app.models.accounts import CustomUser
from src.app.models.attachments import (
    ATTACHMENT_STATUS_STORED,
    RISK_LEVEL_CAUTION,
    RISK_LEVEL_HIGH,
    RISK_METHOD_RULE,
    BidAttachmentFile,
    BidRiskFinding,
)
from src.app.models.bid_preferences import AccountBidPreference
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.copilot import AccountHeldLicense
from src.app.services.copilot.bulk_facts import load_notice_scope_bulk
from src.app.services.copilot.risk_scan import RULE_VERSION, displayed_risk_clauses

pytestmark = pytest.mark.mysql_real

LICENSE_NOTICE = ("R26BK00000001", "000")
EMPTY_NOTICE = ("R26BK00000002", "000")


def test_scope_union_all_runs_on_mysql_without_collation_mismatch(
    mysql_real_session: Session,
) -> None:
    session = mysql_real_session
    assert session.get_bind().dialect.name == "mysql"
    database_name = session.execute(text("SELECT DATABASE()")).scalar_one()
    assert str(database_name).startswith("test_mysql_real_")

    user = CustomUser(username="mysql-real-scope", password="x")
    session.add(user)
    session.flush()

    attachment = BidAttachmentFile(
        bid_ntce_no=LICENSE_NOTICE[0],
        bid_ntce_ord=LICENSE_NOTICE[1],
        seq=1,
        file_name="공고문.pdf",
        ext="pdf",
        size=1024,
        sha256="b" * 64,
        status=ATTACHMENT_STATUS_STORED,
    )
    session.add(attachment)
    session.flush()

    displayed_clause = displayed_risk_clauses()[0]
    session.add_all(
        [
            BidAnnouncementLicenseLimit(
                bid_ntce_no=LICENSE_NOTICE[0],
                bid_ntce_ord=LICENSE_NOTICE[1],
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm="전기공사업 면허제한",
                permsn_indstryty_list="N001,N002",
                bsns_div_nm="용역",
            ),
            BidAnnouncementParticipationRegion(
                bid_ntce_no=LICENSE_NOTICE[0],
                bid_ntce_ord=LICENSE_NOTICE[1],
                lmt_sno="1",
                prtcpt_psbl_rgn_nm="서울특별시",
                bsns_div_nm="용역",
            ),
            AccountBidPreference(
                user_id=user.id,
                license_codes=["N001", "N002"],
                region_code="11",
            ),
            AccountHeldLicense(
                user_id=user.id,
                license_code="N002",
                license_name="전기공사업",
            ),
            BidRiskFinding(
                bid_ntce_no=LICENSE_NOTICE[0],
                bid_ntce_ord=LICENSE_NOTICE[1],
                clause=displayed_clause,
                value="지체상금률 0.1%",
                unit="%",
                level=RISK_LEVEL_HIGH,
                file_id=attachment.id,
                quote="계약상대자는 지체상금을 납부하여야 한다.",
                method=RISK_METHOD_RULE,
                rule_version=RULE_VERSION,
            ),
            BidRiskFinding(
                bid_ntce_no=LICENSE_NOTICE[0],
                bid_ntce_ord=LICENSE_NOTICE[1],
                clause=displayed_clause,
                value="납기 30일",
                unit="일",
                level=RISK_LEVEL_CAUTION,
                file_id=attachment.id,
                method=RISK_METHOD_RULE,
                rule_version=RULE_VERSION,
            ),
        ]
    )
    session.commit()

    facts = load_notice_scope_bulk(session, [LICENSE_NOTICE, EMPTY_NOTICE], user_id=user.id)

    licenses, regions = facts.restrictions[LICENSE_NOTICE]
    assert len(licenses) == 1
    assert licenses[0].lmt_grp_no == "1"
    assert licenses[0].lmt_sno == "1"
    assert licenses[0].lcns_lmt_nm == "전기공사업 면허제한"
    assert licenses[0].permsn_indstryty_list == "N001,N002"
    assert len(regions) == 1
    assert regions[0].lmt_sno == "1"
    assert regions[0].prtcpt_psbl_rgn_nm == "서울특별시"
    assert facts.restrictions[EMPTY_NOTICE] == ([], [])

    assert facts.high_risk_counts == {LICENSE_NOTICE: 1, EMPTY_NOTICE: 0}
    assert facts.user_basis.preference is not None
    assert facts.user_basis.preference.license_codes == ["N001", "N002"]
    assert facts.user_basis.preference.region_code == "11"
    assert facts.user_basis.held_license_codes == ["N002"]
