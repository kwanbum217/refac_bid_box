"""서비스 4개 업종 정답 세트 후보 도구 시험.

운영 DB·네트워크를 쓰지 않습니다. 업종 판정은 isolated_db(SQLite) 픽스처의
면허 제한 행으로 확인하고, 내려받기는 httpx.MockTransport 로 대신합니다.
새 심볼은 기준 코드에서 수집 오류가 아니라 단언 실패로 떨어지도록 시험 함수
안에서 import 합니다.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

G2B = "https://www.g2b.go.kr"
NOW = datetime(2026, 12, 3, 12, 0, 0)


def _raw_data(name: str) -> dict[str, str]:
    return {"ntceSpecFileNm1": name, "ntceSpecDocUrl1": f"{G2B}/{name}"}


def _notice_no(index: int) -> str:
    return f"R26BK{index:08d}"


def _add_notice(
    session,
    index: int,
    *,
    name: str = "",
    file_name: str = "terms.hwpx",
    licenses: tuple[str, ...] = (),
    permit_lists: tuple[str, ...] = (),
    when: datetime = NOW,
) -> None:
    """공고 한 건과 면허 제한 행을 넣습니다. 코드는 '/코드' 형식으로 적습니다."""
    from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
    from src.app.models.bids import BidAnnouncement

    notice_no = _notice_no(index)
    session.add(
        BidAnnouncement(
            bid_ntce_nm=name or f"용역 공고 {index}",
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            category="Servc",
            raw_data=_raw_data(file_name),
            bid_ntce_dt=when - timedelta(days=1),
            collected_at=when,
        )
    )
    for row_index, license_text in enumerate(licenses, start=1):
        session.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=notice_no,
                bid_ntce_ord="000",
                lmt_grp_no="1",
                lmt_sno=str(row_index),
                lcns_lmt_nm=license_text,
                permsn_indstryty_list=None,
                collected_at=when,
            )
        )
    for row_index, permit_text in enumerate(permit_lists, start=len(licenses) + 1):
        session.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=notice_no,
                bid_ntce_ord="000",
                lmt_grp_no="1",
                lmt_sno=str(row_index),
                lcns_lmt_nm=None,
                permsn_indstryty_list=permit_text,
                collected_at=when,
            )
        )


def _paragraph(text: str) -> str:
    return f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>"


def _build_hwpx(paragraphs: list[str]) -> bytes:
    body = "".join(_paragraph(text) for text in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hs:sec xmlns:hs="urn:hs" xmlns:hp="urn:hp">'
        f"{body}</hs:sec>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/section0.xml", xml)
    return buffer.getvalue()


def _hwpx_response(request: httpx.Request) -> httpx.Response:
    data = _build_hwpx(["인력 교체 요구에 즉시 응하여야 한다."])
    return httpx.Response(
        200,
        content=data,
        headers={"content-disposition": 'attachment; filename="terms.hwpx"'},
    )


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_industry_filter_uses_license_codes_not_names(isolated_db) -> None:
    from scripts.copilot_gold_candidates import select_notices

    # 공고명에 업종명이 있어도 코드가 다르면 빠져야 합니다.
    _add_notice(isolated_db, 1, name="경비업 공고", licenses=("경비업/9999",))
    _add_notice(isolated_db, 2, name="일반 공고", licenses=("경비업/1164",))
    _add_notice(isolated_db, 3, name="일반 공고", licenses=("파견업/1172",))
    # 참가자격 목록(permsn_indstryty_list)만 코드를 담은 공고도 잡아야 합니다.
    _add_notice(isolated_db, 4, name="일반 공고", permit_lists=("/1162",))
    _add_notice(isolated_db, 5, name="일반 공고", licenses=("유료직업소개업/5603",))
    # 면허 제한 행이 없는 공고는 업종 필터에서 빠집니다.
    _add_notice(isolated_db, 6, name="일반 공고")
    isolated_db.commit()

    selections = select_notices(
        isolated_db,
        limit=10,
        mix="hwpx=10",
        days=60,
        seed=1,
        industries=["dispatch", "security", "sanitation", "job_placement"],
        now=NOW,
    )
    by_number = {item.bid_ntce_no: item for item in selections}
    assert set(by_number) == {
        _notice_no(2),
        _notice_no(3),
        _notice_no(4),
        _notice_no(5),
    }
    assert by_number[_notice_no(2)].industries == ("security",)
    assert by_number[_notice_no(3)].industries == ("dispatch",)
    assert by_number[_notice_no(4)].industries == ("sanitation",)
    assert by_number[_notice_no(5)].industries == ("job_placement",)
    assert all(item.industry == "" for item in selections)


def test_single_industry_filter_keeps_matched_multi_industries(isolated_db) -> None:
    from scripts.copilot_gold_candidates import select_notices

    _add_notice(isolated_db, 1, licenses=("경비업/1164", "파견업/1172"))
    _add_notice(isolated_db, 2, licenses=("파견업/1172",))
    _add_notice(isolated_db, 3, licenses=("경비업/1164",))
    isolated_db.commit()

    selections = select_notices(
        isolated_db,
        limit=5,
        mix="hwpx=5",
        days=60,
        seed=1,
        industries=["security"],
        now=NOW,
    )
    assert {item.bid_ntce_no for item in selections} == {
        _notice_no(1),
        _notice_no(3),
    }
    first = next(item for item in selections if item.bid_ntce_no == _notice_no(1))
    # 필터에 고른 업종만 담습니다.
    assert first.industries == ("security",)


def test_industry_quota_fills_scarce_industry_first(isolated_db) -> None:
    from scripts.copilot_gold_candidates import select_notices

    # 1·2 번은 두 업종에 모두 걸립니다.
    _add_notice(isolated_db, 1, licenses=("경비업/1164", "파견업/1172"))
    _add_notice(isolated_db, 2, licenses=("경비업/1164", "파견업/1172"))
    _add_notice(isolated_db, 3, licenses=("파견업/1172",))
    _add_notice(isolated_db, 4, licenses=("경비업/1164",))
    _add_notice(isolated_db, 5, licenses=("경비업/1164",))
    isolated_db.commit()

    selections = select_notices(
        isolated_db,
        mix="hwpx=4",
        days=60,
        seed=1,
        industries=["dispatch", "security"],
        industry_quotas={"dispatch": 2, "security": 2},
        now=NOW,
    )
    assert len(selections) == 4
    counts: dict[str, int] = {}
    for item in selections:
        counts[item.industry] = counts.get(item.industry, 0) + 1
    assert counts == {"dispatch": 2, "security": 2}
    # 할당이 같은 첫 회에는 업종 순서(dispatch)를 따르고, 이후 남은 할당이
    # 적은 dispatch 가 먼저 채워집니다.
    dual = [item for item in selections if item.bid_ntce_no in {_notice_no(1), _notice_no(2)}]
    assert {item.industry for item in dual} == {"dispatch"}
    # 같은 데이터·같은 seed 면 같은 배정이 나옵니다.
    again = select_notices(
        isolated_db,
        mix="hwpx=4",
        days=60,
        seed=1,
        industries=["dispatch", "security"],
        industry_quotas={"dispatch": 2, "security": 2},
        now=NOW,
    )
    assert again == selections


def test_industry_pool_fills_small_industry_quota(isolated_db) -> None:
    from scripts.copilot_gold_candidates import select_notices

    # 다수 업종 후보 사이에 소수 업종 후보를 흩어 둡니다. 전체 후보에 한 번만
    # 고정 간격을 걸면 소수 업종이 간격 사이로 빠져 할당을 채우지 못합니다.
    for index in range(1, 61):
        _add_notice(isolated_db, index, licenses=("위생관리용역업/1162",))
    for index in range(61, 65):
        _add_notice(isolated_db, index, licenses=("유료직업소개업/5603",))
    isolated_db.commit()

    selections = select_notices(
        isolated_db,
        days=60,
        seed=20261203,
        industries=["sanitation", "job_placement"],
        industry_quotas={"sanitation": 2, "job_placement": 4},
        now=NOW,
    )
    counts: dict[str, int] = {}
    for item in selections:
        counts[item.industry] = counts.get(item.industry, 0) + 1
    assert counts == {"sanitation": 2, "job_placement": 4}


def test_industry_quota_rejects_unknown_key_and_zero_total() -> None:
    from scripts.copilot_gold_candidates import parse_industry, parse_industry_quotas

    assert parse_industry("security, dispatch,security") == ["security", "dispatch"]
    with pytest.raises(ValueError):
        parse_industry("security,guard")
    assert parse_industry_quotas("sanitation=2,security=1") == {
        "sanitation": 2,
        "security": 1,
    }
    with pytest.raises(ValueError):
        parse_industry_quotas("security=2,guard=1")
    with pytest.raises(ValueError):
        parse_industry_quotas("security=0")


def test_industry_quota_must_be_subset_of_filter(isolated_db) -> None:
    from scripts.copilot_gold_candidates import select_notices

    _add_notice(isolated_db, 1, licenses=("경비업/1164",))
    isolated_db.commit()
    with pytest.raises(ValueError):
        select_notices(
            isolated_db,
            days=60,
            seed=1,
            industries=["security"],
            industry_quotas={"dispatch": 1},
            now=NOW,
        )


def test_without_industry_options_keeps_legacy_output(isolated_db) -> None:
    from scripts.copilot_gold_candidates import (
        NOTICE_COLUMNS,
        label_columns,
        notice_columns,
        run,
    )

    assert notice_columns() == NOTICE_COLUMNS
    assert "업종" not in NOTICE_COLUMNS
    assert "staff_replacement_gold_value" not in label_columns()

    # 면허 제한 행이 없어도 업종 옵션이 없으면 기존처럼 선정합니다.
    for index in range(1, 4):
        _add_notice(isolated_db, index, file_name=f"terms{index}.hwpx")
    isolated_db.commit()

    summary = run(
        isolated_db,
        out_dir="unused",
        limit=3,
        mix="hwpx=3",
        days=60,
        seed=1,
        now=NOW,
        dry_run=True,
    )
    assert summary["selected"] == 3
    assert "industries" not in summary
    assert "industry_counts" not in summary
    assert set(summary["selections"][0]) == {
        "bid_ntce_no",
        "bid_ntce_ord",
        "format",
        "attachment_name",
        "positive",
        "선정 경로",
    }


def test_cli_parses_industry_options() -> None:
    from scripts.copilot_gold_candidates import build_parser

    parser = build_parser()
    defaults = parser.parse_args([])
    assert defaults.industry == ""
    assert defaults.industry_quota == ""
    parsed = parser.parse_args(
        [
            "--industry",
            "dispatch,security",
            "--industry-quota",
            "security=2,dispatch=1",
        ]
    )
    assert parsed.industry == "dispatch,security"
    assert parsed.industry_quota == "security=2,dispatch=1"


def test_run_with_industry_writes_column_and_industry_labels(isolated_db, tmp_path: Path) -> None:
    from scripts.copilot_gold_candidates import (
        INDUSTRY_CLAUSES,
        label_columns,
        notice_columns,
        run,
    )

    _add_notice(isolated_db, 1, licenses=("파견업/1172",))
    _add_notice(isolated_db, 2, licenses=("경비업/1164",))
    isolated_db.commit()

    client = httpx.Client(transport=httpx.MockTransport(_hwpx_response))
    summary = run(
        isolated_db,
        out_dir=tmp_path,
        mix="hwpx=2",
        days=60,
        now=NOW,
        client=client,
        sleep=lambda _seconds: None,
        industries=["dispatch", "security"],
        industry_quotas={"dispatch": 1, "security": 1},
    )
    client.close()

    assert summary["industry_counts"] == {"dispatch": 1, "security": 1}
    notices = _read_csv(tmp_path / "notices.csv")
    assert list(notices[0].keys()) == list(notice_columns(include_industry=True))
    assert [row["업종"] for row in notices] == ["근로자파견사업", "경비업"]

    with (tmp_path / "labels.csv").open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == label_columns(include_industry=True)
        labels = list(reader)
    assert len(labels) == 2
    for clause in INDUSTRY_CLAUSES:
        assert f"{clause}_gold_present" in labels[0]
        assert labels[0][f"{clause}_gold_value"] == ""
        assert f"{clause}_scanner_value" not in labels[0]
        assert labels[0][f"{clause}_gold_present"] == ""
    assert "delay_penalty_scanner_value" in labels[0]


def test_industry_dry_run_reports_counts_without_files(isolated_db, tmp_path: Path) -> None:
    from scripts.copilot_gold_candidates import run

    _add_notice(isolated_db, 1, licenses=("경비업/1164",))
    _add_notice(isolated_db, 2, licenses=("파견업/1172",))
    isolated_db.commit()

    summary = run(
        isolated_db,
        out_dir=tmp_path,
        days=60,
        now=NOW,
        dry_run=True,
        industries=["dispatch", "security"],
        industry_quotas={"security": 1, "dispatch": 1},
    )
    assert summary["selected"] == 2
    assert summary["industry_counts"] == {"security": 1, "dispatch": 1}
    assert summary["industry_quotas"] == {"security": 1, "dispatch": 1}
    assert {row["업종"] for row in summary["selections"]} == {"경비업", "근로자파견사업"}
    assert not (tmp_path / "notices.csv").exists()
