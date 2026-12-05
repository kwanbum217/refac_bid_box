from __future__ import annotations

from datetime import datetime, timedelta


def _row(
    *,
    bid_no: str,
    order: str,
    version: str,
    verdict: str,
    judged_at: datetime,
    category: str = "Servc",
    rule_key: str | None = None,
) -> dict[str, object]:
    return {
        "bid_ntce_no": bid_no,
        "bid_ntce_ord": order,
        "category": category,
        "verdict": verdict,
        "rule_key": rule_key,
        "rule_version": version,
        "judged_at": judged_at,
    }


def test_latest_and_lookup_use_only_promoted_version_and_keep_shadow_rows():
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session

    from src.app.core.db import Base
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION
    from src.app.services.method_reclass_store import (
        latest_verdicts,
        lookup_method_reclassifications,
    )

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    base = datetime(2026, 12, 5, 0, 0, 0)
    with Session(engine) as db:
        db.add_all(
            [
                NoticeMethodReclassification(
                    **_row(
                        bid_no="SHADOW-NEW",
                        order="1",
                        version="legacy",
                        verdict="not_qualification",
                        judged_at=base + timedelta(days=2),
                    )
                ),
                NoticeMethodReclassification(
                    **_row(
                        bid_no="PROMOTED",
                        order="1",
                        version=RULE_VERSION,
                        verdict="qualification",
                        judged_at=base,
                        rule_key="Q-1",
                    )
                ),
                NoticeMethodReclassification(
                    **_row(
                        bid_no="PROMOTED",
                        order="1",
                        version="legacy",
                        verdict="not_qualification",
                        judged_at=base + timedelta(days=1),
                    )
                ),
                NoticeMethodReclassification(
                    **_row(
                        bid_no="NO-PROMOTED",
                        order="1",
                        version="legacy",
                        verdict="qualification",
                        judged_at=base + timedelta(days=3),
                    )
                ),
            ]
        )
        db.commit()

        try:
            latest = latest_verdicts(
                db,
                [("SHADOW-NEW", "1"), ("PROMOTED", "1"), ("NO-PROMOTED", "1")],
                rule_version=RULE_VERSION,
            )
        except TypeError as exc:
            raise AssertionError("승격 버전 조회가 구현되어야 합니다.") from exc
        assert set(latest) == {("PROMOTED", "1")}
        assert latest[("PROMOTED", "1")].verdict == "qualification"
        assert latest[("PROMOTED", "1")].rule_version == RULE_VERSION

        looked_up = lookup_method_reclassifications(
            db,
            [
                ("SHADOW-NEW", "1", "Servc"),
                ("PROMOTED", "1", "Servc"),
                ("NO-PROMOTED", "1", "Servc"),
            ],
        )
        assert set(looked_up) == {("PROMOTED", "1", "Servc")}
        assert looked_up[("PROMOTED", "1", "Servc")].verdict == "qualification"
        assert looked_up[("PROMOTED", "1", "Servc")].rule_key == "Q-1"

        shadow_count = db.scalar(
            select(func.count())
            .select_from(NoticeMethodReclassification)
            .where(NoticeMethodReclassification.rule_version == "legacy")
        )
        assert shadow_count == 3


def test_qualification_keys_with_explicit_promoted_version_ignore_other_versions():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from src.app.core.db import Base
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION
    from src.app.services.method_reclass_store import (
        latest_verdicts,
        qualification_notice_keys,
    )

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    base = datetime(2026, 12, 5, 0, 0, 0)
    with Session(engine) as db:
        db.add_all(
            [
                NoticeMethodReclassification(
                    **_row(
                        bid_no="CURRENT",
                        order="1",
                        version=RULE_VERSION,
                        verdict="qualification",
                        judged_at=base,
                    )
                ),
                NoticeMethodReclassification(
                    **_row(
                        bid_no="CURRENT",
                        order="1",
                        version="legacy",
                        verdict="not_qualification",
                        judged_at=base + timedelta(days=1),
                    )
                ),
                NoticeMethodReclassification(
                    **_row(
                        bid_no="LEGACY",
                        order="1",
                        version="legacy",
                        verdict="qualification",
                        judged_at=base + timedelta(days=2),
                    )
                ),
            ]
        )
        db.commit()

        keys = qualification_notice_keys(db, "Servc", rule_version=RULE_VERSION)
        assert keys == [("CURRENT", "1")]

        legacy_latest = latest_verdicts(db, [("CURRENT", "1"), ("LEGACY", "1")])
        assert set(legacy_latest) == {("CURRENT", "1"), ("LEGACY", "1")}
        assert legacy_latest[("CURRENT", "1")].verdict == "not_qualification"
        assert legacy_latest[("LEGACY", "1")].verdict == "qualification"

        legacy_keys = qualification_notice_keys(db, "Servc")
        assert legacy_keys == [("LEGACY", "1")]
