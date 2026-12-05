"""施肥结算专用接口：回执、额度更正、时段保留、第二次安排与查核视图。

路径同时提供两组别名，便于从“施肥管理”（/api/fertilizer/...）与
“施肥结算”（/api/fertilizer-settlement/...）两个入口访问同一套领域逻辑：

- GET  /api/fertilizer-settlement/state?plot=&batch=   地块+批号的可查核账户
- POST /api/fert-receipts                             提交结算施肥回执（幂等）
- POST /api/fert-receipts/{id}/submit                 待录回执上报为实用凭据
- POST /api/fert-approvals                            第一次施肥批准
- POST /api/fert-approvals/{id}/adjust                负责人更正剩余额度
- POST /api/fert-approvals/{id}/issue                下达现场执行
- POST /api/fert-arrangements                         凭结算单办理第二次安排
- GET  /api/fert-settlements                          地块用肥结算单清单
- GET  /api/fert-slots / POST /api/fert-slots         当日施肥时段
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.services.fertilizer_settlement import SettlementError, settlement_service

router = APIRouter(tags=["施肥结算"])


def _body(payload: dict[str, Any] | None) -> dict[str, Any]:
    """兼容扁平 JSON 与通用资源接口的 ``{"values": {...}}`` 包装。"""
    if not isinstance(payload, dict):
        return {}
    values = payload.get("values")
    return values if isinstance(values, dict) else payload


def _fail(exc: SettlementError) -> dict[str, Any]:
    # 与统一动作接口一致：业务不通过返回 200 + ok=False，便于前端按消息提示。
    return {"ok": False, "message": str(exc)}


# ---------------------------------------------------------------------------
# 查核视图
# ---------------------------------------------------------------------------

@router.get("/api/fertilizer-settlement/state")
@router.get("/api/fertilizer/settlement/state")
def settlement_state(
    plot: str = Query(..., description="地块编号 / 登记编号 / 地块名称，如 东地"),
    batch: str | None = Query(default=None, description="肥料批号；回执按地块+批号核对"),
    date: str | None = Query(default=None, description="施肥日期 YYYY-MM-DD，用于当日时段"),
) -> dict[str, Any]:
    try:
        return {"ok": True, "state": settlement_service.plot_state(plot, batch, date)}
    except SettlementError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/fertilizer-settlement/plots/{plot_ref}/entry")
@router.get("/api/fertilizer/plot-entry/{plot_ref}")
def plot_fertilizer_entry(plot_ref: str) -> dict[str, Any]:
    """地块台账中“该地块的施肥安排入口”所需的聚合卡片。"""
    return {"ok": True, "entry": settlement_service.plot_ledger_entry(plot_ref)}


@router.get("/api/fert-approvals")
@router.get("/api/fertilizer/approvals")
def list_approvals(
    plot: str | None = Query(default=None),
    batch: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = settlement_service.list_approvals(plot=plot, batch=batch, status=status)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/api/fert-approvals/{approval_id}")
@router.get("/api/fertilizer/approvals/{approval_id}")
def get_approval(approval_id: int) -> dict[str, Any]:
    detail = settlement_service.approval_detail(approval_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"施肥批准安排 {approval_id} 不存在")
    return {"ok": True, "entry": detail, **{k: v for k, v in detail.items() if k in (
        "申请编号", "地块", "批号", "批准用量", "已实用量", "调整前批准", "调整后剩余",
        "时段已保留", "可下达现场执行", "现场执行已下达", "结算待落单", "消耗情况",
        "消耗是否等于批准")}}


@router.get("/api/fert-receipts")
@router.get("/api/fertilizer/receipts")
def list_receipts(
    plot: str | None = Query(default=None),
    batch: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = settlement_service.list_receipts(plot=plot, batch=batch, status=status)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/api/fert-settlements")
@router.get("/api/fertilizer/settlements")
def list_settlements(
    plot: str | None = Query(default=None),
    batch: str | None = Query(default=None),
) -> dict[str, Any]:
    items = settlement_service.list_vouchers(plot=plot, batch=batch)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/api/fert-settlements/{voucher_id}")
def get_settlement(voucher_id: int) -> dict[str, Any]:
    voucher = settlement_service.get_voucher(voucher_id)
    if voucher is None:
        raise HTTPException(status_code=404, detail=f"地块用肥结算单 {voucher_id} 不存在")
    receipts = [r for r in settlement_service.list_receipts(plot=voucher.get("地块"),
                                                            batch=voucher.get("批号"))
                if r.get("结算单号") == voucher.get("结算单号")]
    return {"ok": True, "entry": voucher, "receipts": receipts}


@router.get("/api/fert-slots")
@router.get("/api/fertilizer/slots")
def list_slots(date: str | None = Query(default=None)) -> dict[str, Any]:
    items = settlement_service.list_slots(date)
    return {"ok": True, "items": items, "total": len(items)}


# ---------------------------------------------------------------------------
# 时段登记与保留
# ---------------------------------------------------------------------------

@router.post("/api/fert-slots")
@router.post("/api/fertilizer/slots")
def create_slot(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        slot = settlement_service.create_slot(_body(payload))
        return {"ok": True, "message": f"施肥时段 {slot['时段编号']} 已登记", "entry": slot}
    except SettlementError as exc:
        return _fail(exc)


@router.post("/api/fert-slots/{slot_id}/reserve")
def reserve_slot(slot_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    values = _body(payload)
    try:
        approval_no = str(values.get("申请编号") or values.get("approval_no") or "").strip()
        if not approval_no:
            return _fail(SettlementError("保留时段必须提供申请编号"))
        slot = settlement_service.reserve_slot(slot_id, approval_no, str(values.get("值班员") or ""))
        return {"ok": True, "message": f"时段 {slot['时段编号']} 已保留给 {approval_no}", "entry": slot}
    except SettlementError as exc:
        return _fail(exc)


# ---------------------------------------------------------------------------
# 第一次施肥批准
# ---------------------------------------------------------------------------

@router.post("/api/fert-approvals")
@router.post("/api/fertilizer/approvals")
def create_approval(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        entry = settlement_service.create_approval(_body(payload), sequence="第一次")
        return {"ok": True, "message": f"东地类施肥批准已登记：{entry['申请编号']}，批准 {entry['批准用量']} 公斤",
                "entry": entry}
    except SettlementError as exc:
        return _fail(exc)


@router.post("/api/fert-approvals/{approval_id}/adjust")
def adjust_approval(approval_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        result = settlement_service.adjust_quota(approval_id, _body(payload))
        approval = result["approval"]
        adjustment = result["adjustment"]
        return {
            "ok": True,
            "message": (f"剩余额度已更正为 {adjustment['更正后剩余']} 公斤"
                        f"（调整前批准 {adjustment['调整前批准']}，更正记录 {adjustment['调整单号']}）"),
            "entry": approval,
            "adjustment": adjustment,
        }
    except SettlementError as exc:
        return _fail(exc)


@router.post("/api/fert-approvals/{approval_id}/issue")
def issue_approval(approval_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        result = settlement_service.issue_field_execution(approval_id, _body(payload))
        return {"ok": True, "message": result.get("message", "现场执行已下达"),
                "entry": result["approval"], "duplicate": result.get("duplicate", False)}
    except SettlementError as exc:
        return _fail(exc)


# ---------------------------------------------------------------------------
# 结算施肥回执
# ---------------------------------------------------------------------------

@router.post("/api/fert-receipts")
@router.post("/api/fertilizer/receipts")
def submit_receipt(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        return settlement_service.submit_receipt(_body(payload))
    except SettlementError as exc:
        return _fail(exc)


@router.post("/api/fert-receipts/{receipt_id}/submit")
def submit_draft_receipt(receipt_id: int) -> dict[str, Any]:
    try:
        return settlement_service.submit_draft_receipt(receipt_id)
    except SettlementError as exc:
        return _fail(exc)


# ---------------------------------------------------------------------------
# 第二次安排（凭地块用肥结算单）
# ---------------------------------------------------------------------------

@router.post("/api/fert-arrangements")
@router.post("/api/fertilizer/arrangements")
def create_arrangement(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        return settlement_service.arrange_second(_body(payload))
    except SettlementError as exc:
        return _fail(exc)


@router.post("/api/fert-arrangements/{arrangement_id}/complete")
@router.post("/api/fertilizer/arrangements/{arrangement_id}/complete")
def complete_arrangement(arrangement_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        return settlement_service.complete_arrangement(arrangement_id, _body(payload))
    except SettlementError as exc:
        return _fail(exc)
