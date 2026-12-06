"""工段确认凭证台账接口。

围绕“申请 → 确认凭证 → 重叠核验 → 完结预审 → 施工单领取/退回 → 方案完结”
提供独立资源接口；所有写接口要求携带幂等键，施工回执重放时返回首次结果。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.segment_ledger.service import segment_ledger_service

router = APIRouter(prefix="/api/segment-ledger", tags=["工段确认凭证台账"])


class ApplicationPayload(BaseModel):
    plan_id: int
    segment_code: str = Field(min_length=1)
    start_meter: float
    end_meter: float
    leader: str = Field(min_length=1)
    source_page: str = ""
    idempotency_key: str = Field(min_length=1)


class ConfirmPayload(BaseModel):
    idempotency_key: str = Field(min_length=1)


class OverlapPayload(BaseModel):
    voucher_nos: list[str] = Field(min_length=1)
    revoke: list[str] = Field(default_factory=list)
    idempotency_key: str = Field(min_length=1)


class ClaimPayload(BaseModel):
    plan_id: int
    segment_code: str = Field(min_length=1)
    start_meter: float
    end_meter: float
    team: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)


class ReturnPayload(BaseModel):
    reason: str = ""
    idempotency_key: str = Field(min_length=1)


class ClosePlanPayload(BaseModel):
    segment_codes: list[str] = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)


def _unwrap(result: tuple[dict[str, Any] | None, str | None]) -> dict[str, Any]:
    payload, error = result
    if error:
        raise HTTPException(status_code=409, detail=error)
    return payload  # type: ignore[return-value]


@router.post("/applications", summary="提交分段施工完成申请（幂等）")
def submit_application(payload: ApplicationPayload) -> dict[str, Any]:
    return _unwrap(segment_ledger_service.submit_application(payload.model_dump()))


@router.post("/applications/{application_id}/confirm", summary="确认申请并生成工段确认凭证（幂等）")
def confirm_application(application_id: int, payload: ConfirmPayload) -> dict[str, Any]:
    return _unwrap(
        segment_ledger_service.confirm_application(
            application_id, payload.idempotency_key)
    )


@router.post("/overlap-resolutions", summary="办理重叠核验，可撤销重复申报凭证（幂等）")
def resolve_overlap(payload: OverlapPayload) -> dict[str, Any]:
    return _unwrap(
        segment_ledger_service.resolve_overlap(
            payload.voucher_nos, payload.idempotency_key, payload.revoke)
    )


@router.post("/prechecks", summary="发起方案完结预审（按凭证并集复算有效长度）")
def create_precheck(plan_id: int, segment_code: str) -> dict[str, Any]:
    return segment_ledger_service.precheck(plan_id, segment_code)


@router.post("/plans/{plan_id}/close", summary="依据工段确认凭证办理方案完结（幂等）")
def close_plan(plan_id: int, payload: ClosePlanPayload) -> dict[str, Any]:
    return _unwrap(
        segment_ledger_service.close_plan(
            plan_id, payload.segment_codes, payload.idempotency_key)
    )


@router.post("/work-orders", summary="领取下一段施工单，占用范围防重发（幂等）")
def claim_work_order(payload: ClaimPayload) -> dict[str, Any]:
    return _unwrap(segment_ledger_service.claim_work_order(payload.model_dump()))


@router.post("/work-orders/{claim_id}/return", summary="在途冲突退回施工单，区间恢复可领取（幂等）")
def return_work_order(claim_id: int, payload: ReturnPayload) -> dict[str, Any]:
    return _unwrap(
        segment_ledger_service.return_work_order(
            claim_id, payload.reason, payload.idempotency_key)
    )


@router.get("/applications", summary="完成申请台账")
def list_applications(plan_id: int | None = None, segment_code: str | None = None):
    return {"items": segment_ledger_service.list_applications(plan_id, segment_code)}


@router.get("/vouchers", summary="工段确认凭证台账")
def list_vouchers(plan_id: int | None = None, segment_code: str | None = None,
                  include_revoked: bool = True):
    return {"items": segment_ledger_service.list_vouchers(
        plan_id, segment_code, include_revoked)}


@router.get("/vouchers/{voucher_no}/trail", summary="按凭证号查回原确认及全链路来源")
def voucher_trail(voucher_no: str) -> dict[str, Any]:
    trail = segment_ledger_service.voucher_trail(voucher_no)
    if trail is None:
        raise HTTPException(status_code=404, detail=f"凭证 {voucher_no} 不存在")
    return trail


@router.get("/prechecks", summary="完结预审快照台账")
def list_prechecks(plan_id: int | None = None, segment_code: str | None = None):
    return {"items": segment_ledger_service.list_prechecks(plan_id, segment_code)}


@router.get("/work-orders", summary="施工单领取/退回台账")
def list_claims(plan_id: int | None = None, segment_code: str | None = None):
    return {"items": segment_ledger_service.list_claims(plan_id, segment_code)}


@router.get("/plans/{plan_id}/segments/{segment_code}/effective-progress",
            summary="复算同一工段的有效进度（区间并集，重叠只算一次）")
def effective_progress(plan_id: int, segment_code: str) -> dict[str, Any]:
    return segment_ledger_service.effective_progress(plan_id, segment_code)


@router.get("/plans/{plan_id}/segments/{segment_code}/claimable",
            summary="查询当前可领取区间（已确认并集扣除已占用）")
def claimable(plan_id: int, segment_code: str) -> dict[str, Any]:
    return segment_ledger_service.claimable(plan_id, segment_code)
