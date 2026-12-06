"""R20/R21 补验签章定位与来源不混拼的验收测试。"""
from __future__ import annotations

import pytest

from app.services import SERVICES
from app.services.reverification import (
    ReverificationError,
    ReverificationService,
    RvRepository,
)


@pytest.fixture
def rv() -> ReverificationService:
    service = ReverificationService(RvRepository())
    service.reset()
    service.seed_canonical_scenario(start_acceptance=False)
    yield service
    service.reset()


def test_search_by_certificate_interval_and_conclusion_keeps_r20_r21(rv: ReverificationService) -> None:
    result = rv.search_locations(
        {
            "certificate_no": "CERT-REV-SAME",
            "start_time": "2026-12-01T10:00:00+08:00",
            "end_time": "2026-12-01T10:00:59+08:00",
            "verify_conclusion": "验签通过",
        }
    )

    assert result["total"] == 2
    assert [item["result_no"] for item in result["items"]] == ["R20", "R21"]
    assert len({item["id"] for item in result["items"]}) == 2
    assert all(item["certificate_no"] == "CERT-REV-SAME" for item in result["items"])
    assert result["items"][0]["lookup_credential"] == "BV-LOOKUP-R20"
    assert result["items"][1]["lookup_credential"] == "BV-LOOKUP-R21"


def test_original_time_interval_and_result_number_remain_searchable_after_correction(
    rv: ReverificationService,
) -> None:
    original = rv.search_locations(
        {
            "result_no": "R20",
            "time_field": "original",
            "start_time": "2026-12-01T10:01:00+08:00",
            "end_time": "2026-12-01T10:01:59+08:00",
        }
    )
    assert [item["result_no"] for item in original["items"]] == ["R20"]

    recovery = rv.search_locations(
        {
            "result_no": "R20",
            "start_time": "2026-12-01T10:00:00+08:00",
            "end_time": "2026-12-01T10:02:00+08:00",
        }
    )
    assert recovery["total"] == 1
    assert recovery["items"][0]["result_no"] == "R20"
    assert recovery["items"][0]["time_corrected"] is True


def test_conclusion_and_independent_round_filters(rv: ReverificationService) -> None:
    pending = rv.search_locations({"verify_conclusion": "待核验"})
    assert [item["result_no"] for item in pending["items"]] == ["R22"]

    other_cert = rv.search_locations({"certificate_no": "CERT-ROUND-OTHER"})
    assert [item["result_no"] for item in other_cert["items"]] == ["R30"]

    other_round = rv.search_locations({"round_id": "ROUND-OTHER-202612"})
    assert [item["result_no"] for item in other_round["items"]] == ["R30"]


def test_acceptance_without_credential_stays_pending_and_cannot_sign(rv: ReverificationService) -> None:
    case = rv.create_case({"result_no": "R20", "accepted_by": "补验员"})

    assert case["status"] == "已受理"
    assert case["adoption"] is None
    assert case["selected_evidence_id"] is None
    assert {qualification["type"] for qualification in case["qualifications"]} == {
        "old_time_review",
        "corrected_evidence",
    }
    assert {evidence["evidence_no"] for evidence in case["evidence"]} == {
        "TS-OLD-R20",
        "CORR-R20",
        "TS-NEW-R20-LATE",
    }

    resumed = rv.resume_case(case["id"], {"lookup_credential": "BV-LOOKUP-R20"})
    assert resumed["ok"] is False
    assert "没有已确认来源" in resumed["message"]
    assert resumed["can_issue_timestamp"] is False
    assert rv.get_case_detail(case["id"])["status"] == "时间戳补验待核"
    assert rv.review_queue()["total"] == 0


def test_old_time_path_freezes_actual_source_and_later_round_does_not_rewrite_it(
    rv: ReverificationService,
) -> None:
    case = rv.create_case({"result_no": "R20"})
    selected = rv.select_evidence(case["id"], "TS-OLD-R20", actor="补验员")

    assert selected["adoption"]["basis"] == "original_time"
    assert selected["adoption"]["time"] == "2026-12-01T10:01:00+08:00"
    assert selected["adoption"]["qualification_no"] == "QUAL-R20-OLD"

    resumed = rv.resume_case(
        case["id"],
        {"lookup_credential": "BV-LOOKUP-R20", "actor": "timestamp-service"},
    )
    assert resumed["ok"] is True
    assert resumed["case"]["status"] == "待复核"
    assert resumed["timestamp_no"] == "TS-REV-R20-original_time"

    queue = rv.review_queue()
    assert queue["total"] == 1
    assert queue["items"][0]["id"] == case["id"]

    approved = rv.review_case(case["id"], {"decision": "approve", "reviewer": "复核员"})
    assert approved["status"] == "已生效"
    snapshot = approved["source_snapshot"]
    assert snapshot["basis"] == "original_time"
    assert snapshot["time"] == "2026-12-01T10:01:00+08:00"
    assert snapshot["evidence_no"] == "TS-OLD-R20"

    with pytest.raises(ReverificationError, match="已经生效"):
        rv.select_evidence(case["id"], "TS-NEW-R20-LATE")

    another = rv.register_another_round(
        case["id"],
        {
            "result_no": "R31",
            "certificate_no": "CERT-REV-SAME",
            "signed_at": "2026-12-03T10:00:00+08:00",
            "verify_conclusion": "验签通过",
            "round_id": "ROUND-AFTER-EFFECTIVE",
            "evidence": {
                "evidence_no": "TS-R31",
                "kind": "old_timestamp",
                "credential": "TOKEN-TS-R31",
                "evidence_time": "2026-12-03T10:00:00+08:00",
                "source_confirmed": True,
            },
        },
    )

    assert another["new_location"]["result_no"] == "R31"
    old_case = rv.get_case_detail(case["id"])
    assert old_case["adoption"]["time"] == "2026-12-01T10:01:00+08:00"
    assert old_case["source_snapshot"]["time"] == "2026-12-01T10:01:00+08:00"
    assert old_case["source_snapshot"]["evidence_no"] == "TS-OLD-R20"
    assert rv.search_locations({"result_no": "R31"})["total"] == 1


def test_corrected_evidence_path_uses_new_credential_and_corrected_time(rv: ReverificationService) -> None:
    case = rv.create_case({"result_no": "R20"})
    selected = rv.select_evidence(case["id"], "TS-NEW-R20-LATE")

    assert selected["adoption"]["basis"] == "corrected_time"
    assert selected["adoption"]["time"] == "2026-12-01T10:00:05+08:00"
    assert selected["adoption"]["evidence_no"] == "TS-NEW-R20-LATE"
    assert selected["adoption"]["qualification_no"] == "QUAL-R20-CORRECT"

    resumed = rv.timestamp_continue(
        {"lookup_credential": "BV-LOOKUP-R20", "case_id": case["id"]}
    )
    assert resumed["ok"] is True
    assert "更正后证明" in resumed["message"]
    assert rv.get_case_detail(case["id"])["status"] == "待复核"

    approved = rv.review_case(case["id"], {"decision": "approve"})
    assert approved["source_snapshot"]["evidence_no"] == "TS-NEW-R20-LATE"
    assert approved["source_snapshot"]["time"] == "2026-12-01T10:00:05+08:00"


def test_unconfirmed_original_signature_cannot_be_paired_with_late_file(rv: ReverificationService) -> None:
    case = rv.create_case({"result_no": "R22"})

    with pytest.raises(ReverificationError) as exc_info:
        rv.select_evidence(case["id"], "LATE-FILE-R22")

    assert "来源未确认" in str(exc_info.value)
    assert exc_info.value.entry is not None
    assert exc_info.value.entry["status"] == "时间戳补验待核"

    resumed = rv.resume_case(case["id"])
    assert resumed["ok"] is False
    assert resumed["can_issue_timestamp"] is False
    assert rv.review_queue()["total"] == 0

    with pytest.raises(ReverificationError, match="只有待复核案件"):
        rv.review_case(case["id"], {"decision": "approve"})


def test_interruption_recovery_and_restart_keep_result_searchable(rv: ReverificationService) -> None:
    case = rv.create_case({"result_no": "R20"})
    rv.interrupt_case(case["id"], {"reason": "迟到证明导致办理中断"})
    assert rv.get_case_detail(case["id"])["status"] == "办理中断"

    found = rv.search_locations(
        {
            "result_no": "R20",
            "start_time": "2026-12-01T10:00:00+08:00",
            "end_time": "2026-12-01T10:02:00+08:00",
        }
    )
    assert found["total"] == 1

    restarted = ReverificationService(RvRepository())
    assert restarted.get_case_detail(case["id"])["status"] == "办理中断"
    restarted.recover_case(case["id"])
    restarted.select_evidence(case["id"], "TS-NEW-R20-LATE")
    resumed = restarted.resume_case(case["id"], {"lookup_credential": "BV-LOOKUP-R20"})
    assert resumed["ok"] is True
    assert restarted.get_case_detail(case["id"])["status"] == "待复核"


def test_cross_result_credential_and_duplicate_result_are_rejected(rv: ReverificationService) -> None:
    case_r20 = rv.create_case({"result_no": "R20"})
    with pytest.raises(ReverificationError, match="结果编号不一致"):
        rv.select_evidence(case_r20["id"], "LATE-FILE-R22")

    with pytest.raises(ReverificationError, match="已存在"):
        rv.create_location(
            {
                "result_no": "R20",
                "certificate_no": "CERT-REV-SAME",
                "signed_at": "2026-12-01T10:00:05+08:00",
            }
        )


def test_timestamp_service_can_continue_by_lookup_credential_with_evidence(rv: ReverificationService) -> None:
    case = rv.create_case({"result_no": "R20"})
    result = rv.timestamp_continue(
        {
            "lookup_credential": "BV-LOOKUP-R20",
            "evidence_id": "CORR-R20",
            "actor": "timestamp-service",
        }
    )
    assert result["ok"] is True
    detail = rv.get_case_detail(case["id"])
    assert detail["status"] == "待复核"
    assert detail["adoption"]["evidence_no"] == "CORR-R20"
    assert detail["adoption"]["basis"] == "corrected_time"


def test_existing_generic_result_row_is_searchable_and_materializes_case(rv: ReverificationService) -> None:
    result_service = SERVICES["result"]
    entry, missing = result_service.create_entry(
        {
            "结果编号": "R99-GENERIC",
            "证书编号": "CERT-GENERIC-99",
            "签名值": "SIG-R99",
            "签名时间": "2026-12-04T09:00:00+08:00",
            "验签状态": "验签通过",
            "负责人": "补验员",
            "附注": "由通用签名结果接口登记",
        }
    )
    assert entry is not None
    assert missing == []

    page = rv.search_locations({"certificate_no": "CERT-GENERIC-99"})
    assert [item["result_no"] for item in page["items"]] == ["R99-GENERIC"]
    assert page["items"][0]["id"] == f"result-{entry['id']}"

    case = rv.create_case({"result_no": "R99-GENERIC"})
    assert case["status"] == "已受理"
    assert isinstance(case["location"]["id"], int)
    assert case["location"]["certificate_no"] == "CERT-GENERIC-99"
    assert rv.get_location_by_ref("R99-GENERIC")["id"] == case["location"]["id"]
