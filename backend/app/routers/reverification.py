"""补验签章定位与补验编排 API。

所有业务判断都在 ``app.services.reverification`` 中；路由只负责参数兼容和
统一响应。为便于验收脚本按不同命名习惯调用，同一检索能力注册了
``/api/reverification/locations``、``/api/signature-locations`` 和
``/api/result/locate`` 三组路径。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.services.reverification import (
    ReverificationError,
    ReverificationNotFound,
    reverification_service as service,
)

router = APIRouter(prefix="/api", tags=["补验签章定位"])


async def read_json_body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    # 兼容通用资源接口常用的 {"values": {...}} / {"payload": {...}} 信封，
    # 同时保留顶层 action、actor、remark 等控制字段。
    for envelope_key in ("values", "payload", "data"):
        inner = data.get(envelope_key)
        if isinstance(inner, dict):
            merged = dict(data)
            merged.update(inner)
            return merged
    return data


def business_error(exc: ReverificationError) -> dict[str, Any]:
    return {
        "ok": False,
        "message": str(exc),
        "entry": getattr(exc, "entry", None),
    }


# ---------------------------------------------------------------------------
# 定位检索
# ---------------------------------------------------------------------------
@router.get("/reverification")
def list_reverification_cases_root(request: Request) -> dict[str, Any]:
    return service.list_cases(dict(request.query_params))


@router.get("/reverification/locations")
@router.get("/reverification/locate")
@router.get("/reverification/search")
@router.get("/signature-locations")
@router.get("/result/locate")
def search_signature_locations(request: Request) -> dict[str, Any]:
    try:
        return service.search_locations(dict(request.query_params))
    except ReverificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/reverification/locations/search")
@router.post("/reverification/search")
async def search_signature_locations_by_body(request: Request) -> dict[str, Any]:
    try:
        body = await read_json_body(request)
        filters = body.get("filters") if isinstance(body.get("filters"), dict) else body
        return service.search_locations(filters)
    except ReverificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/reverification/locations")
async def create_signature_location(request: Request) -> dict[str, Any]:
    try:
        location = service.create_location(await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": "补验签章定位已登记", "entry": location}


@router.get("/reverification/locations/{ref}")
def get_signature_location(ref: str) -> dict[str, Any]:
    try:
        return service.present_location(service.get_location_by_ref(ref))
    except ReverificationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/reverification/locations/{ref}/correct-time")
async def correct_signature_time(ref: str, request: Request) -> dict[str, Any]:
    try:
        location = service.correct_location_time(ref, await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": "签章时间已更正，旧时间版本继续保留", "entry": location}


# ---------------------------------------------------------------------------
# 凭据与资格
# ---------------------------------------------------------------------------
@router.get("/reverification/evidence")
def list_evidence(request: Request) -> dict[str, Any]:
    return service.list_evidence(dict(request.query_params))


@router.post("/reverification/evidence")
async def create_evidence(request: Request) -> dict[str, Any]:
    try:
        evidence = service.create_evidence(await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": "时间戳凭据/证明已登记", "entry": evidence}


@router.post("/reverification/evidence/{evidence_ref}/confirm")
async def confirm_evidence(evidence_ref: str, request: Request) -> dict[str, Any]:
    body = await read_json_body(request)
    actor = str(body.get("actor") or body.get("reviewer") or "管理员")
    try:
        evidence = service.confirm_evidence(evidence_ref, actor=actor)
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": "凭据来源已确认", "entry": evidence}


@router.get("/reverification/qualifications")
def list_qualifications(request: Request) -> dict[str, Any]:
    return service.list_qualifications(dict(request.query_params))


@router.post("/reverification/qualifications")
async def create_qualification(request: Request) -> dict[str, Any]:
    try:
        qualification = service.create_qualification(await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": "补验资格已登记", "entry": qualification}


@router.post("/reverification/qualifications/{qualification_ref}/approve")
async def approve_qualification(qualification_ref: str, request: Request) -> dict[str, Any]:
    body = await read_json_body(request)
    actor = str(body.get("approver") or body.get("actor") or "管理员")
    try:
        qualification = service.approve_qualification(qualification_ref, actor=actor)
    except ReverificationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "message": "独立资格已批准", "entry": qualification}


# ---------------------------------------------------------------------------
# 补验受理、续办、待复核和生效
# ---------------------------------------------------------------------------
@router.get("/reverification/cases")
def list_cases(request: Request) -> dict[str, Any]:
    return service.list_cases(dict(request.query_params))


@router.get("/reverification/review-queue")
def review_queue(request: Request) -> dict[str, Any]:
    query = dict(request.query_params)
    try:
        page = int(query.get("page", 1))
        size = int(query.get("size", 50))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="分页参数必须是整数")
    return service.review_queue(page=page, size=size)


@router.post("/reverification/cases")
@router.post("/reverification")
async def create_case(request: Request) -> dict[str, Any]:
    try:
        case = service.create_case(await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": f"已提交 {case.get('result_no')} 的补验受理", "entry": case}


@router.get("/reverification/cases/{case_ref}")
@router.get("/reverification/{case_ref}")
def get_case(case_ref: str) -> dict[str, Any]:
    try:
        return service.get_case_detail(case_ref)
    except ReverificationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/reverification/cases/{case_ref}/select-evidence")
async def select_case_evidence(case_ref: str, request: Request) -> dict[str, Any]:
    body = await read_json_body(request)
    evidence_ref = body.get("evidence_id") or body.get("evidence_ref") or body.get("credential_id")
    actor = str(body.get("actor") or body.get("operator") or "补验员")
    if evidence_ref is None:
        return business_error(ReverificationError("请指定要采用的时间凭据或证明"))
    try:
        case = service.select_evidence(case_ref, evidence_ref, actor=actor)
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": "已锁定唯一采用来源", "entry": case}


@router.post("/reverification/cases/{case_ref}/resume")
async def resume_case(case_ref: str, request: Request) -> dict[str, Any]:
    try:
        return service.resume_case(case_ref, await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)


@router.post("/reverification/cases/{case_ref}/issue-timestamp")
async def issue_case_timestamp(case_ref: str, request: Request) -> dict[str, Any]:
    body = await read_json_body(request)
    body.setdefault("issue", True)
    result = service.resume_case(case_ref, body)
    if not result.get("ok"):
        return business_error(ReverificationError(result.get("message", "时间戳续办未通过"), entry=result.get("case")))
    return result


@router.post("/reverification/cases/{case_ref}/review")
async def review_case(case_ref: str, request: Request) -> dict[str, Any]:
    try:
        case = service.review_case(case_ref, await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    message = "补验复核已通过，原补验生效" if case.get("status") == "已生效" else "补验已驳回"
    return {"ok": True, "message": message, "entry": case}


@router.post("/reverification/cases/{case_ref}/interrupt")
async def interrupt_case(case_ref: str, request: Request) -> dict[str, Any]:
    try:
        case = service.interrupt_case(case_ref, await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": "补验办理已中断，定位与案件数据保留", "entry": case}


@router.post("/reverification/cases/{case_ref}/recover")
async def recover_case(case_ref: str, request: Request) -> dict[str, Any]:
    try:
        case = service.recover_case(case_ref, await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    return {"ok": True, "message": "补验办理已恢复", "entry": case}


@router.post("/reverification/cases/{case_ref}/actions")
async def run_case_action(case_ref: str, request: Request) -> dict[str, Any]:
    """兼容工作台统一动作契约：``{"action": "时间戳续办", "values": {...}}``。"""
    body = await read_json_body(request)
    action = str(body.get("action") or body.get("动作") or "").strip()
    actor = str(body.get("actor") or body.get("operator") or "补验员")
    try:
        if action in {"select-evidence", "select_evidence", "选择凭据", "采用凭据", "选定凭据", "采用此来源"}:
            evidence_ref = (
                body.get("evidence_id")
                or body.get("evidence_ref")
                or body.get("credential_id")
                or body.get("凭据编号")
            )
            case = service.select_evidence(case_ref, evidence_ref, actor=actor)
            return {"ok": True, "message": "已锁定唯一采用来源", "entry": case}

        if action in {"resume", "continue", "时间戳续办", "续办", "凭查找凭证续办", "时间戳服务续办"}:
            return service.resume_case(case_ref, body)

        if action in {"review-approve", "review_approve", "approve", "复核通过", "复核同意", "通过", "生效"}:
            case = service.review_case(
                case_ref,
                {
                    "decision": "approve",
                    "reviewer": body.get("reviewer") or body.get("复核员") or actor,
                    "remark": body.get("remark") or body.get("复核意见") or "",
                },
            )
            return {"ok": True, "message": "复核通过，原补验生效", "entry": case}

        if action in {"review-reject", "review_reject", "reject", "拒绝", "驳回", "不予补验"}:
            case = service.review_case(
                case_ref,
                {
                    "decision": "reject",
                    "reviewer": body.get("reviewer") or body.get("复核员") or actor,
                    "remark": body.get("remark") or body.get("复核意见") or "",
                },
            )
            return {"ok": True, "message": "补验已驳回", "entry": case}

        if action in {"interrupt", "中断", "办理中断", "标记中断"}:
            case = service.interrupt_case(case_ref, body)
            return {"ok": True, "message": "补验办理已中断", "entry": case}

        if action in {"recover", "恢复", "恢复办理"}:
            case = service.recover_case(case_ref, body)
            return {"ok": True, "message": "补验办理已恢复", "entry": case}

        return business_error(ReverificationError(f"未知补验案件动作：{action or '<空>'}"))
    except ReverificationError as exc:
        return business_error(exc)


@router.post("/reverification/locations/{ref}/actions")
async def run_location_action(ref: str, request: Request) -> dict[str, Any]:
    """定位记录上的统一动作，目前支持提交未指定凭据的补验受理。"""
    body = await read_json_body(request)
    action = str(body.get("action") or body.get("动作") or "").strip()
    if action in {"accept", "create-case", "提交补验受理", "补验受理", "受理", "提交受理"}:
        payload = dict(body)
        payload["location_ref"] = ref
        try:
            case = service.create_case(payload)
        except ReverificationError as exc:
            return business_error(exc)
        return {"ok": True, "message": f"已提交 {case.get('result_no')} 的补验受理", "entry": case}
    return business_error(ReverificationError(f"未知补验定位动作：{action or '<空>'}"))


@router.post("/reverification/cases/{case_ref}/new-round")
async def register_new_round(case_ref: str, request: Request) -> dict[str, Any]:
    try:
        result = service.register_another_round(case_ref, await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)
    return result


# ---------------------------------------------------------------------------
# 时间戳服务凭查找凭证续办；提供语义化别名
# ---------------------------------------------------------------------------
@router.post("/reverification/timestamp/continue")
@router.post("/timestamp/reverification-continue")
async def timestamp_continue(request: Request) -> dict[str, Any]:
    try:
        return service.timestamp_continue(await read_json_body(request))
    except ReverificationError as exc:
        return business_error(exc)


# ---------------------------------------------------------------------------
# 验收场景与本地重置
# ---------------------------------------------------------------------------
@router.post("/reverification/scenario/seed")
@router.post("/reverification/scenario/load")
@router.post("/reverification/demo/seed")
@router.post("/reverification/setup")
async def seed_scenario(request: Request) -> dict[str, Any]:
    body = await read_json_body(request)
    return service.seed_canonical_scenario(
        reset_first=bool(body.get("reset_first", True)),
        start_acceptance=bool(body.get("start_acceptance", False)),
    )


@router.post("/reverification/reset")
@router.post("/reverification/scenario/reset")
@router.post("/reverification/demo/reset")
def reset_reverification() -> dict[str, Any]:
    return service.reset()
