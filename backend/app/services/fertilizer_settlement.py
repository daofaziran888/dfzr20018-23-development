"""施肥结算领域服务：地块用肥结算单、结算施肥回执、额度更正与第二次施肥安排。

业务背景（施肥管理补齐“同次作业 → 可恢复结算单”链路）：

- 东地一次批准 18 公斤；第一次现场作业实际使用 9 公斤，实用回执可能在断网时
  暂存在现场端，重新进入系统后补传。
- 地块负责人可把“剩余额度”更正为 5 公斤；``使用量``、``调整前批准``、
  ``调整后剩余`` 三个数字分别留痕、可单独查核。
- 回执只按 ``(地块, 批号)`` 核对：西地的用肥不得冲抵东地授权。
- 同一张 9 公斤回执重提只结算一次（回执编号 / 内容指纹幂等）。
- 待录且未用的记录不是实用凭据，不计入使用量。
- 第二次安排凭地块用肥结算单办理，可授权量只按办理当时仍可落实的额度
  （更正后剩余减去已正式安排量）核定。
- 结算尚待现场落单时，原申请可查明当日时段是否已保留、能否下达现场执行；
  实用凭据出现后可查明某次批准实际消耗了多少公斤。

所有数据落在 ``store`` 的 sqlite 模块表中，跨进程/断网重进后仍可对上账。
"""
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from app.services.base import BaseModuleService
from app.store import Store, store

# ---------------------------------------------------------------------------
# 常量与字段别名
# ---------------------------------------------------------------------------

VOUCHER_MODULE = "fertilizer_settlement"
APPROVAL_MODULE = "fert_approval"
RECEIPT_MODULE = "fert_receipt"
ADJUSTMENT_MODULE = "fert_adjustment"
SLOT_MODULE = "fert_slot"

# 只有这些回执状态代表“已出现实用凭据”，才允许计入使用量。
COUNTED_RECEIPT_STATUS = {"已回执", "已结算", "已上报", "实用已确认"}
DRAFT_RECEIPT_STATUS = {"待录", "草稿", "待上报", "待回执"}

APPROVAL_STATUS_DRAFT = "草稿"
APPROVAL_STATUS_READY = "待下达"        # 批准/安排已落单，时段已保留，可下达现场执行
APPROVAL_STATUS_ISSUED = "已下达"       # 现场执行单已下达
APPROVAL_STATUS_SETTLED = "已结算"      # 对应作业已有结算单
APPROVAL_STATUS_WITHDRAWN = "已撤回"

SLOT_FREE = "空闲"
SLOT_RESERVED = "已保留"

PLOT_FIELDS = ["地块", "地块名称", "关联地块", "地块编号", "名称"]
BATCH_FIELDS = ["批号", "肥料批号", "批次号", "肥料批次号"]
QTY_FIELDS = [
    "实际用量", "实用量", "使用量", "实际使用量", "用量", "施用量",
    "实际用量公斤", "实际使用公斤", "数量",
]
RECEIPT_NO_FIELDS = [
    "回执编号", "回执单号", "回执号", "凭证编号", "结算回执号",
    "receipt_no", "receipt_id", "client_receipt_id", "idempotency_key",
    "幂等键", "客户端幂等键", "client_token",
]
APPROVAL_REF_FIELDS = [
    "申请编号", "批准编号", "安排编号", "授权编号", "作业编号", "审批编号",
    "approval_no", "approval_id",
]
DATE_FIELDS = ["施肥日期", "作业日期", "施用日期", "回执日期", "业务日期", "日期"]
OPERATOR_FIELDS = ["操作人", "填报人", "现场负责人", "负责人", "值班员", "经办人"]
REASON_FIELDS = ["更正原因", "调整原因", "原因", "备注说明", "备注"]
SLOT_REF_FIELDS = ["时段编号", "时段号", "slot_id"]
SLOT_NAME_FIELDS = ["时段", "时段名称", "施肥时段", "时间时段"]


class SettlementError(ValueError):
    """业务规则不满足；路由层转成 ``ok=False`` 的统一动作结果。"""


# ---------------------------------------------------------------------------
# 数值与地块解析
# ---------------------------------------------------------------------------

def parse_kg(value: Any, *, field: str = "用量") -> int | float:
    """把 ``18`` / ``"18"`` / ``"9公斤"`` / ``"5 kg"`` 解析为公斤数。"""
    if isinstance(value, bool):
        raise SettlementError(f"{field}不能是布尔值")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value or "").strip()
        if not text:
            raise SettlementError(f"缺少{field}")
        cleaned = text.replace(",", "").replace("，", "")
        match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
        if not match:
            raise SettlementError(f"{field}「{value}」无法识别为公斤数")
        number = float(match.group(0))
        low = cleaned.lower()
        if "斤" in cleaned and "公斤" not in cleaned and "千克" not in cleaned and "kg" not in low:
            number /= 2.0  # 1 斤 = 0.5 公斤
    if number < 0:
        raise SettlementError(f"{field}不能为负数")
    if abs(number - round(number)) < 1e-9:
        return int(round(number))
    return round(number, 3)


def pick(values: dict[str, Any], fields: list[str], default: Any = "") -> Any:
    for field in fields:
        if field in values and values[field] not in (None, ""):
            return values[field]
    return default


def text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def row_status(row: dict[str, Any]) -> str:
    """领域记录同时写中文“状态”与框架约定的小写 ``status``，读取时两者兼容。"""
    return text(row.get("状态") or row.get("status"))


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_text() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def resolve_plot(ref: Any) -> dict[str, Any] | None:
    """按台账中的登记编号 / 地块编号 / 地块名称 / id 解析地块。"""
    if ref is None or not str(ref).strip():
        return None
    ref_s = str(ref).strip()
    plots = store.rows("plot")
    if ref_s.isdigit():
        hit = next((p for p in plots if int(p.get("id", -1)) == int(ref_s)), None)
        if hit is not None:
            return hit
    exact_fields = ["登记编号", "地块编号", "地块名称", "名称", "地块"]
    for field in exact_fields:
        hit = next((p for p in plots if str(p.get(field, "")) == ref_s), None)
        if hit is not None:
            return hit
    for field in exact_fields:
        hit = next(
            (p for p in plots
             if str(p.get(field, ""))
             and (ref_s in str(p.get(field, "")) or str(p.get(field, "")) in ref_s)),
            None,
        )
        if hit is not None:
            return hit
    return next((p for p in plots if str(p.get("id", "")) == ref_s), None)


def plot_identity(plot_row: dict[str, Any] | None, raw_ref: str) -> dict[str, str]:
    """返回结算域使用的规范化地块身份：plot_key 跨记录稳定，label 保留业务叫法。"""
    if plot_row is not None:
        reg_no = text(plot_row.get("登记编号")) or text(plot_row.get("地块编号"))
        label = (
            text(plot_row.get("地块名称"))
            or text(plot_row.get("地块"))
            or text(plot_row.get("地块编号"))
            or raw_ref
        )
        return {
            "plot_key": reg_no or f"plot-{plot_row.get('id')}",
            "地块": label,
            "关联地块": text(plot_row.get("登记编号")),
            "地块编号": text(plot_row.get("地块编号")),
        }
    return {"plot_key": f"free:{raw_ref}", "地块": raw_ref, "关联地块": "", "地块编号": raw_ref}


# ---------------------------------------------------------------------------
# 多模块原子工作单元
# ---------------------------------------------------------------------------

@contextmanager
def unit_of_work(modules: list[str]) -> Iterator[tuple[dict[str, list[dict[str, Any]]], set[str]]]:
    """一个 sqlite 连接内读出多个模块的 JSON 行集合，提交时一次性写回所有脏模块。

    避免在同一线程里嵌套 ``Store.edit`` 导致两个写事务互相等待。
    """
    db = store.connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        rows_map: dict[str, list[dict[str, Any]]] = {
            name: Store.read(db, name) for name in modules
        }
        dirty: set[str] = set()
        yield rows_map, dirty  # type: ignore[misc]
        for name in dirty:
            payload = json.dumps(rows_map[name], ensure_ascii=False)
            db.execute(
                "INSERT INTO modules(name, records) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                (name, payload),
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def make_no(prefix: str, seq: int, date_str: str | None = None) -> str:
    day = (date_str or today_text()).replace("-", "")
    return f"{prefix}-{day}-{seq:04d}"


def same_qty(a: Any, b: Any) -> bool:
    try:
        return abs(float(parse_kg(a)) - float(parse_kg(b))) < 1e-9
    except SettlementError:
        return False


# ---------------------------------------------------------------------------
# 领域服务
# ---------------------------------------------------------------------------

class FertilizerSettlementService(BaseModuleService):
    """地块用肥结算单模块的通用服务 + 施肥结算全部领域操作。"""

    MODULE = VOUCHER_MODULE
    ENTITY = "地块用肥结算单"
    OPERATION_TERM = "生成结算单"
    LIST_FIELDS = [
        "结算单号", "地块", "关联地块", "地块编号", "批号", "作业编号", "申请编号",
        "回执编号", "实用量", "单位", "结算状态", "结算时间", "负责人", "备注说明",
    ]
    REQUIRED_FIELDS = ["结算单号", "地块", "批号", "实用量"]
    STATUS_ORDER = ["待结算", "已结算", "已撤回"]
    ACTION_RULES = {"确认结算": "已结算", "撤回结算单": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回结算单"]
    ACTION_HOLD = None

    # -- 通用登记校验：手工补录结算单时用量必须是可解析的公斤数 --------------
    def _validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        qty = values.get("实用量") or values.get("使用量")
        if qty not in (None, ""):
            try:
                parse_kg(qty, field="实用量")
            except SettlementError as exc:
                errors.append(str(exc))
        plot_ref = pick(values, PLOT_FIELDS)
        if plot_ref and resolve_plot(plot_ref) is None and not text(values.get("地块")):
            errors.append(f"地块 {plot_ref} 不在地块台账中")
        return errors

    # =======================================================================
    # 时段
    # =======================================================================

    def list_slots(self, date: str | None = None) -> list[dict[str, Any]]:
        rows = store.rows(SLOT_MODULE)
        if date:
            rows = [r for r in rows if text(r.get("施肥日期")) == date]
        return sorted(rows, key=lambda r: (text(r.get("施肥日期")), int(r.get("序号", 0) or 0), r.get("id", 0)))

    def create_slot(self, values: dict[str, Any]) -> dict[str, Any]:
        date_str = text(pick(values, DATE_FIELDS)) or today_text()
        name = text(pick(values, SLOT_NAME_FIELDS)) or "施肥时段"
        start = text(values.get("开始时间"))
        end = text(values.get("结束时间"))
        duty = text(pick(values, OPERATOR_FIELDS))
        seq = values.get("序号")
        with unit_of_work([SLOT_MODULE]) as (rows_map, dirty):
            slots = rows_map[SLOT_MODULE]
            if seq in (None, ""):
                day_slots = [r for r in slots if text(r.get("施肥日期")) == date_str]
                seq = max((int(r.get("序号", 0) or 0) for r in day_slots), default=0) + 1
            seq = int(seq)
            slot_id = next_id(slots)
            slot = {
                "id": slot_id,
                "status": SLOT_FREE,
                "pending": False,
                "abnormal": False,
                "时段编号": text(values.get("时段编号")) or make_no("SLOT", slot_id, date_str),
                "施肥日期": date_str,
                "时段名称": name,
                "时段": name,
                "开始时间": start,
                "结束时间": end,
                "序号": seq,
                "保留状态": SLOT_FREE,
                "保留申请编号": "",
                "值班员": duty,
                "负责人": duty,
                "备注说明": text(values.get("备注说明")),
                "创建时间": now_text(),
            }
            slots.append(slot)
            dirty.add(SLOT_MODULE)
        return slot

    def reserve_slot(self, slot_id: int, approval_no: str, duty: str = "") -> dict[str, Any]:
        with unit_of_work([SLOT_MODULE, APPROVAL_MODULE]) as (rows_map, dirty):
            slots = rows_map[SLOT_MODULE]
            slot = next((r for r in slots if int(r.get("id", 0)) == int(slot_id)), None)
            if slot is None:
                raise SettlementError(f"施肥时段 {slot_id} 不存在")
            if slot.get("保留状态") == SLOT_RESERVED and slot.get("保留申请编号") != approval_no:
                raise SettlementError(
                    f"时段 {slot.get('时段编号')}（{slot.get('时段名称')}）已被 "
                    f"{slot.get('保留申请编号')} 保留，不能重复保留"
                )
            slot["保留状态"] = SLOT_RESERVED
            slot["status"] = SLOT_RESERVED
            slot["保留申请编号"] = approval_no
            if duty:
                slot["值班员"] = duty
            dirty.add(SLOT_MODULE)
            approval = self._find_approval_locked(rows_map[APPROVAL_MODULE], no=approval_no)
            if approval is not None:
                approval["时段编号"] = slot.get("时段编号")
                approval["时段"] = slot.get("时段名称")
                approval["时段已保留"] = True
                dirty.add(APPROVAL_MODULE)
            return dict(slot)

    # =======================================================================
    # 施肥批准 / 安排
    # =======================================================================

    def list_approvals(self, plot: str | None = None, batch: str | None = None,
                       status: str | None = None) -> list[dict[str, Any]]:
        rows = store.rows(APPROVAL_MODULE)
        if plot:
            identity = self._identity_for(plot, None)
            rows = [r for r in rows if self._same_plot(r, identity)]
        if batch:
            rows = [r for r in rows if text(r.get("批号")) == text(batch)]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return sorted(rows, key=lambda r: int(r.get("id", 0)))

    def get_approval(self, approval_id: int) -> dict[str, Any] | None:
        return next((r for r in store.rows(APPROVAL_MODULE) if int(r.get("id", 0)) == int(approval_id)), None)

    def create_approval(self, values: dict[str, Any], *, sequence: str = "第一次") -> dict[str, Any]:
        """登记一笔施肥批准（第一次授权）或第二次安排（草稿/正式）。

        第一次批准只登记授权量与时段；第二次安排请走 :meth:`arrange_second`，
        那里强制凭结算单并按办理时可落实额度核定。
        """
        raw_plot = text(pick(values, PLOT_FIELDS))
        if not raw_plot:
            raise SettlementError("缺少地块：回执与授权只按本地块核对，请提供地块编号或地块名称")
        batch = text(pick(values, BATCH_FIELDS))
        if not batch:
            raise SettlementError("缺少批号：结算回执必须核对地块与肥料批号")
        approved = parse_kg(pick(values, ["批准用量", "批准数量", "授权量", "核定用量", "安排用量", "用量"]),
                            field="批准用量")
        if approved <= 0:
            raise SettlementError("批准用量必须大于 0 公斤")
        date_str = text(pick(values, DATE_FIELDS)) or today_text()
        operator = text(pick(values, OPERATOR_FIELDS))
        plot_row = resolve_plot(raw_plot)
        identity = plot_identity(plot_row, raw_plot)

        explicit_no = text(pick(values, APPROVAL_REF_FIELDS))
        with unit_of_work([APPROVAL_MODULE, SLOT_MODULE]) as (rows_map, dirty):
            approvals = rows_map[APPROVAL_MODULE]
            slots = rows_map[SLOT_MODULE]
            approval_id = next_id(approvals)
            approval_no = explicit_no or make_no(
                "FAPP", approval_id, date_str) + ("-2" if sequence == "第二次" else "-1")
            if any(text(r.get("申请编号")) == approval_no for r in approvals):
                raise SettlementError(f"申请编号 {approval_no} 已存在")

            slot = self._match_slot_locked(slots, values, date_str)
            slot_no = text(values.get("时段编号")) or (slot.get("时段编号") if slot else "")
            slot_name = text(pick(values, SLOT_NAME_FIELDS)) or (slot.get("时段名称") if slot else "")
            reserve = bool(values.get("保留时段", True))
            slot_reserved = False
            if slot is not None and reserve:
                if slot.get("保留状态") == SLOT_RESERVED and slot.get("保留申请编号") not in ("", approval_no):
                    raise SettlementError(
                        f"当日时段 {slot.get('时段编号')} 已被 {slot.get('保留申请编号')} 保留")
                slot["保留状态"] = SLOT_RESERVED
                slot["status"] = SLOT_RESERVED
                slot["保留申请编号"] = approval_no
                if operator:
                    slot["值班员"] = operator
                dirty.add(SLOT_MODULE)
                slot_reserved = True
            elif slot_no:
                slot_reserved = bool(slot and slot.get("保留状态") == SLOT_RESERVED)

            is_draft = bool(values.get("草稿") or text(values.get("状态")) == APPROVAL_STATUS_DRAFT)
            approval = {
                "id": approval_id,
                "status": APPROVAL_STATUS_DRAFT if is_draft else APPROVAL_STATUS_READY,
                "pending": is_draft,
                "abnormal": False,
                "申请编号": approval_no,
                "次序": sequence,
                "批次次序": 2 if sequence == "第二次" else 1,
                **identity,
                "批号": batch,
                "肥料名称": text(values.get("肥料名称")),
                "批准用量": approved,
                "单位": "公斤",
                "调整前批准": approved if sequence == "第一次" else None,
                "调整后剩余": None,
                "已实用量": 0,
                "待录未用量": 0,
                "施肥日期": date_str,
                "时段编号": slot_no,
                "时段": slot_name,
                "时段已保留": slot_reserved,
                "现场执行状态": "未下达",
                "现场下达时间": "",
                "负责人": operator,
                "值班员": operator,
                "来源结算单": text(values.get("结算单号") or values.get("来源结算单")),
                "备注说明": text(pick(values, REASON_FIELDS)),
                "创建时间": now_text(),
                "额度更正记录": [],
            }
            approvals.append(approval)
            dirty.add(APPROVAL_MODULE)
        return self.enrich_approval(approval)

    def adjust_quota(self, approval_id: int, values: dict[str, Any]) -> dict[str, Any]:
        """地块负责人把剩余额度更正到指定公斤数；调整前后均留痕、可分别查核。"""
        target = parse_kg(
            pick(values, ["调整后剩余", "更正后剩余", "剩余额度", "剩余用量", "更正目标剩余", "剩余"]),
            field="调整后剩余",
        )
        if target < 0:
            raise SettlementError("调整后剩余额度不能为负")
        reason = text(pick(values, REASON_FIELDS))
        operator = text(pick(values, OPERATOR_FIELDS)) or "地块负责人"
        with unit_of_work([APPROVAL_MODULE, ADJUSTMENT_MODULE]) as (rows_map, dirty):
            approvals = rows_map[APPROVAL_MODULE]
            approval = next((r for r in approvals if int(r.get("id", 0)) == int(approval_id)), None)
            if approval is None:
                raise SettlementError(f"施肥批准 {approval_id} 不存在")
            if approval.get("status") == APPROVAL_STATUS_WITHDRAWN:
                raise SettlementError("已撤回的批准不能更正额度")
            approved = parse_kg(approval.get("批准用量"), field="批准用量")
            if target > approved:
                raise SettlementError(
                    f"更正后剩余 {target} 公斤不能超过本次批准 {approved} 公斤")
            before = approval.get("调整后剩余")
            before_value = parse_kg(before, field="调整前剩余") if before not in (None, "") else approved
            used = self._sum_counted_receipts(rows_map[RECEIPT_MODULE] if RECEIPT_MODULE in rows_map else store.rows(RECEIPT_MODULE),
                                              plot_key=approval.get("plot_key") or approval.get("关联地块") or approval.get("地块编号"),
                                              batch=text(approval.get("批号")))
            # 更正动作以负责人认定的剩余为准；系统侧已结算实用量单独留痕，不覆盖更正值。
            adjustment_id = next_id(rows_map[ADJUSTMENT_MODULE])
            adjustment_no = make_no("FADJ", adjustment_id, text(approval.get("施肥日期")))
            record = {
                "id": adjustment_id,
                "status": "已更正",
                "pending": False,
                "abnormal": False,
                "调整单号": adjustment_no,
                "申请编号": approval.get("申请编号"),
                "地块": approval.get("地块"),
                "plot_key": approval.get("plot_key"),
                "关联地块": approval.get("关联地块"),
                "批号": approval.get("批号"),
                "调整前批准": approval.get("调整前批准") or approved,
                "批准用量": approved,
                "调整前剩余": before_value,
                "更正后剩余": target,
                "核减数量": _clean(before_value - target),
                "系统已实用量": used,
                "负责人": operator,
                "调整时间": now_text(),
                "更正原因": reason,
                "备注说明": reason,
            }
            rows_map[ADJUSTMENT_MODULE].append(record)
            dirty.add(ADJUSTMENT_MODULE)

            approval["调整后剩余"] = target
            approval["最近更正单号"] = adjustment_no
            history = approval.setdefault("额度更正记录", [])
            history.append({
                "调整单号": adjustment_no,
                "调整前剩余": before_value,
                "调整后剩余": target,
                "核减数量": record["核减数量"],
                "负责人": operator,
                "时间": record["调整时间"],
                "原因": reason,
            })
            approval["备注说明"] = text(approval.get("备注说明")) or reason
            dirty.add(APPROVAL_MODULE)
        return {"approval": self.enrich_approval(approval), "adjustment": record}

    def issue_field_execution(self, approval_id: int, values: dict[str, Any] | None = None) -> dict[str, Any]:
        """对原申请下达现场执行单；返回时段保留与可下达状态。"""
        values = values or {}
        with unit_of_work([APPROVAL_MODULE, SLOT_MODULE]) as (rows_map, dirty):
            approval = next((r for r in rows_map[APPROVAL_MODULE]
                             if int(r.get("id", 0)) == int(approval_id)), None)
            if approval is None:
                raise SettlementError(f"施肥批准 {approval_id} 不存在")
            if approval.get("status") == APPROVAL_STATUS_WITHDRAWN:
                raise SettlementError("已撤回的申请不能下达现场执行")
            slot = self._slot_for_approval(rows_map[SLOT_MODULE], approval)
            slot_reserved = bool(slot and slot.get("保留状态") == SLOT_RESERVED) or bool(approval.get("时段已保留"))
            if approval.get("现场执行状态") == "已下达":
                return {"approval": self.enrich_approval(approval), "duplicate": True,
                        "message": "现场执行单已下达，请勿重复下达"}
            if approval.get("时段编号") and not slot_reserved:
                raise SettlementError(
                    f"当日时段 {approval.get('时段编号')} 尚未保留，不能下达现场执行")
            approval["现场执行状态"] = "已下达"
            approval["现场下达时间"] = now_text()
            approval["status"] = APPROVAL_STATUS_ISSUED
            approval["pending"] = False
            if slot is not None:
                slot["现场执行已下达"] = True
                dirty.add(SLOT_MODULE)
            dirty.add(APPROVAL_MODULE)
            return {"approval": self.enrich_approval(approval), "duplicate": False,
                    "message": f"地块 {approval.get('地块')} 批号 {approval.get('批号')} 的现场执行已下达"}

    # =======================================================================
    # 回执（幂等、只认地块+批号、仅实用凭据计数）
    # =======================================================================

    def submit_receipt(self, values: dict[str, Any]) -> dict[str, Any]:
        raw_plot = text(pick(values, PLOT_FIELDS))
        if not raw_plot:
            raise SettlementError("回执缺少地块：回执只核对本地块，请提供地块编号或地块名称")
        batch = text(pick(values, BATCH_FIELDS))
        if not batch:
            raise SettlementError("回执缺少批号：回执只核对本地块和批号")
        qty = parse_kg(pick(values, QTY_FIELDS), field="实际用量")
        if qty <= 0:
            raise SettlementError("实际用量必须大于 0 公斤；待录未用记录请以草稿暂存，不能冒充实用")
        date_str = text(pick(values, DATE_FIELDS)) or today_text()
        operator = text(pick(values, OPERATOR_FIELDS))
        receipt_no = text(pick(values, RECEIPT_NO_FIELDS))
        approval_ref = text(pick(values, APPROVAL_REF_FIELDS))
        draft = bool(values.get("草稿") or values.get("待录") or text(values.get("状态")) in DRAFT_RECEIPT_STATUS)
        plot_row = resolve_plot(raw_plot)
        identity = plot_identity(plot_row, raw_plot)

        with unit_of_work([RECEIPT_MODULE, APPROVAL_MODULE, VOUCHER_MODULE, SLOT_MODULE]) as (rows_map, dirty):
            receipts = rows_map[RECEIPT_MODULE]
            approvals = rows_map[APPROVAL_MODULE]
            vouchers = rows_map[VOUCHER_MODULE]

            # 1) 幂等：显式回执编号 / 幂等键优先
            if receipt_no:
                existing = next((r for r in receipts
                                 if text(r.get("回执编号")) == receipt_no
                                 or text(r.get("幂等键")) == receipt_no), None)
                if existing is not None:
                    return self._duplicate_receipt_result(existing, rows_map)
            # 2) 内容指纹：同一现场作业的同一张回执重提（可能没有编号）只结算一次
            fingerprint = self._receipt_fingerprint(identity["plot_key"], batch, approval_ref, qty,
                                                   date_str, text(values.get("现场单号") or values.get("作业编号")),
                                                   operator)
            existing = next((r for r in receipts if r.get("内容指纹") == fingerprint
                            and row_status(r) in COUNTED_RECEIPT_STATUS | DRAFT_RECEIPT_STATUS), None)
            if existing is not None and row_status(existing) in COUNTED_RECEIPT_STATUS:
                return self._duplicate_receipt_result(existing, rows_map)

            receipt_id = next_id(receipts)
            if not receipt_no:
                receipt_no = make_no("RCV", receipt_id, date_str)
            approval = self._match_approval_locked(approvals, identity, batch, approval_ref)
            voucher_key = self._voucher_key(identity["plot_key"], batch, approval)

            receipt = {
                "id": receipt_id,
                "status": "待录" if draft else "已回执",
                "状态": "待录" if draft else "已回执",
                "pending": draft,
                "abnormal": False,
                "回执编号": receipt_no,
                "幂等键": text(values.get("幂等键") or values.get("idempotency_key")),
                "内容指纹": fingerprint,
                **identity,
                "批号": batch,
                "实际用量": qty,
                "使用量": qty if not draft else 0,
                "单位": "公斤",
                "施肥日期": date_str,
                "作业编号": text(values.get("作业编号") or (approval.get("申请编号") if approval else "")),
                "申请编号": approval.get("申请编号", "") if approval else approval_ref,
                "次序": approval.get("次序", "") if approval else "",
                "操作人": operator,
                "填报人": operator,
                "来源": text(values.get("来源")) or ("现场离线回执补传" if values.get("离线") else "现场回执"),
                "实用凭据": not draft,
                "现场单号": text(values.get("现场单号")),
                "上报时间": "" if draft else now_text(),
                "备注说明": text(values.get("备注说明")),
                "创建时间": now_text(),
                "结算单号": "",
            }
            receipts.append(receipt)
            dirty.add(RECEIPT_MODULE)

            if draft:
                return {
                    "ok": True, "duplicate": False, "draft": True,
                    "message": f"回执 {receipt_no} 已暂存为待录；未确认实用前不计入使用量",
                    "receipt": dict(receipt), "settlement": None,
                    "state": self._state_locked(rows_map, identity, batch),
                }

            # 3) 实用凭据落账：回写批准已实用量
            if approval is not None:
                approval["已实用量"] = _clean(parse_kg(approval.get("已实用量", 0)) + qty)
                approval["pending"] = False
                if approval.get("现场执行状态") != "已下达":
                    approval["现场执行状态"] = "已作业"
                dirty.add(APPROVAL_MODULE)

            # 4) 生成/累加同次作业的地块用肥结算单（可恢复凭证）
            voucher = self._upsert_voucher_locked(vouchers, receipt, approval, rows_map, dirty)
            receipt["结算单号"] = voucher["结算单号"]
            dirty.add(RECEIPT_MODULE)

            state = self._state_locked(rows_map, identity, batch)
            return {
                "ok": True, "duplicate": False, "draft": False,
                "message": (f"回执 {receipt_no} 已核对地块 {identity['地块']} 与批号 {batch} 并结算 "
                            f"{qty} 公斤；结算单 {voucher['结算单号']} 已可恢复查核"),
                "receipt": dict(receipt), "settlement": dict(voucher), "state": state,
            }

    def submit_draft_receipt(self, receipt_id: int) -> dict[str, Any]:
        """把“待录且未用”的暂存回执上报为实用凭据（补传/确认）。"""
        with unit_of_work([RECEIPT_MODULE, APPROVAL_MODULE, VOUCHER_MODULE]) as (rows_map, dirty):
            receipts = rows_map[RECEIPT_MODULE]
            receipt = next((r for r in receipts if int(r.get("id", 0)) == int(receipt_id)), None)
            if receipt is None:
                raise SettlementError(f"回执 {receipt_id} 不存在")
            if row_status(receipt) in COUNTED_RECEIPT_STATUS:
                return self._duplicate_receipt_result(receipt, rows_map)
            receipt["状态"] = "已回执"
            receipt["status"] = "已回执"
            receipt["pending"] = False
            receipt["实用凭据"] = True
            receipt["使用量"] = receipt.get("实际用量")
            receipt["上报时间"] = now_text()
            dirty.add(RECEIPT_MODULE)
            identity = {"plot_key": receipt.get("plot_key") or receipt.get("关联地块"),
                        "地块": receipt.get("地块", ""), "关联地块": receipt.get("关联地块", ""),
                        "地块编号": receipt.get("地块编号", "")}
            approvals = rows_map[APPROVAL_MODULE]
            approval = self._match_approval_locked(
                approvals, identity, text(receipt.get("批号")), text(receipt.get("申请编号")))
            if approval is not None:
                approval["已实用量"] = _clean(parse_kg(approval.get("已实用量", 0))
                                              + parse_kg(receipt.get("实际用量")))
                dirty.add(APPROVAL_MODULE)
            voucher = self._upsert_voucher_locked(rows_map[VOUCHER_MODULE], receipt, approval, rows_map, dirty)
            receipt["结算单号"] = voucher["结算单号"]
            dirty.add(RECEIPT_MODULE)
            return {
                "ok": True, "duplicate": False, "message": f"回执 {receipt.get('回执编号')} 已上报并结算",
                "receipt": dict(receipt), "settlement": dict(voucher),
                "state": self._state_locked(rows_map, identity, text(receipt.get("批号"))),
            }

    def list_receipts(self, plot: str | None = None, batch: str | None = None,
                      status: str | None = None) -> list[dict[str, Any]]:
        rows = store.rows(RECEIPT_MODULE)
        if plot:
            identity = self._identity_for(plot, None)
            rows = [r for r in rows if self._same_plot(r, identity)]
        if batch:
            rows = [r for r in rows if text(r.get("批号")) == text(batch)]
        if status:
            rows = [r for r in rows if r.get("状态") == status]
        return sorted(rows, key=lambda r: int(r.get("id", 0)))

    # =======================================================================
    # 地块用肥结算单
    # =======================================================================

    def list_vouchers(self, plot: str | None = None, batch: str | None = None) -> list[dict[str, Any]]:
        rows = store.rows(VOUCHER_MODULE)
        if plot:
            identity = self._identity_for(plot, None)
            rows = [r for r in rows if self._same_plot(r, identity)]
        if batch:
            rows = [r for r in rows if text(r.get("批号")) == text(batch)]
        return sorted(rows, key=lambda r: int(r.get("id", 0)), reverse=True)

    def get_voucher(self, voucher_id: int) -> dict[str, Any] | None:
        return next((r for r in store.rows(VOUCHER_MODULE) if int(r.get("id", 0)) == int(voucher_id)), None)

    def get_voucher_by_no(self, voucher_no: str) -> dict[str, Any] | None:
        return store.find_by_field(VOUCHER_MODULE, "结算单号", voucher_no)

    # =======================================================================
    # 第二次安排：凭结算单，按办理时仍可落实的量授权
    # =======================================================================

    def arrange_second(self, values: dict[str, Any]) -> dict[str, Any]:
        voucher_no = text(pick(values, ["结算单号", "结算单编号", "voucher_no", "settlement_no"]))
        voucher_id = values.get("结算单id") or values.get("voucher_id")
        voucher: dict[str, Any] | None = None
        if voucher_no:
            voucher = self.get_voucher_by_no(voucher_no)
        elif voucher_id not in (None, ""):
            voucher = self.get_voucher(int(voucher_id))
        if voucher is None and (voucher_no or voucher_id not in (None, "")):
            raise SettlementError(f"地块用肥结算单 {voucher_no or voucher_id} 不存在，第二次安排必须凭结算单办理")

        raw_plot = text(pick(values, PLOT_FIELDS)) or text(voucher.get("地块") if voucher else "")
        batch = text(pick(values, BATCH_FIELDS)) or text(voucher.get("批号") if voucher else "")
        if not raw_plot:
            raise SettlementError("第二次安排缺少地块")
        if not batch:
            raise SettlementError("第二次安排缺少批号")
        plot_row = resolve_plot(raw_plot)
        identity = plot_identity(plot_row, raw_plot)

        requested = parse_kg(pick(values, ["安排用量", "第二次用量", "批准用量", "用量", "申请用量"]),
                              field="第二次安排用量")
        if requested <= 0:
            raise SettlementError("第二次安排用量必须大于 0 公斤")
        date_str = text(pick(values, DATE_FIELDS)) or text(voucher.get("结算时间", "")[:10]) or today_text()
        operator = text(pick(values, OPERATOR_FIELDS)) or "值班员"
        draft_stage = bool(values.get("草稿") or values.get("开始提交") or text(values.get("阶段")) == "开始提交")

        with unit_of_work([APPROVAL_MODULE, SLOT_MODULE, VOUCHER_MODULE, RECEIPT_MODULE,
                          ADJUSTMENT_MODULE]) as (rows_map, dirty):
            approvals = rows_map[APPROVAL_MODULE]
            slots = rows_map[SLOT_MODULE]
            vouchers = rows_map[VOUCHER_MODULE]

            if voucher is not None:
                # 凭单办理：结算单必须属于同一地块、同一批号（西地单据不能办东地安排）
                if not self._same_plot(voucher, identity) or text(voucher.get("批号")) != batch:
                    raise SettlementError(
                        "结算单的地块/批号与第二次安排不一致：回执只核对本地块和批号，"
                        "西地用肥不得冲抵东地授权")
                live_voucher = next((v for v in vouchers if int(v.get("id", -1)) == int(voucher["id"])), voucher)
                if text(live_voucher.get("结算状态")) != "已结算" and row_status(live_voucher) != "已结算":
                    raise SettlementError("结算单尚未完成结算，不能凭以办理第二次安排")

            account = self._account_locked(rows_map, identity, batch)
            available = account["可授权余量"]
            if not draft_stage and requested > available + 1e-9:
                raise SettlementError(
                    f"第二次安排 {_clean(requested)} 公斤超过办理时仍可落实的额度 "
                    f"{_clean(available)} 公斤（调整后剩余 {account['调整后剩余']}，"
                    f"已正式安排 {account['已安排用量']}）")

            approval_id = next_id(approvals)
            explicit_no = text(pick(values, APPROVAL_REF_FIELDS))
            approval_no = explicit_no or make_no("FAPP", approval_id, date_str) + "-2"
            if any(text(r.get("申请编号")) == approval_no for r in approvals):
                raise SettlementError(f"安排编号 {approval_no} 已存在")

            slot = self._match_slot_locked(slots, values, date_str)
            slot_no = text(values.get("时段编号")) or (slot.get("时段编号") if slot else "")
            slot_name = text(pick(values, SLOT_NAME_FIELDS)) or (slot.get("时段名称") if slot else "最后施肥时段")
            slot_reserved = False
            if slot is not None:
                if slot.get("保留状态") == SLOT_RESERVED and slot.get("保留申请编号") not in ("", approval_no):
                    raise SettlementError(
                        f"当日时段 {slot.get('时段编号')}（{slot.get('时段名称')}）已被 "
                        f"{slot.get('保留申请编号')} 保留；该时段是当日最后一个施肥时段，请改选其他时段")
                if not draft_stage or values.get("保留时段", True):
                    slot["保留状态"] = SLOT_RESERVED
                    slot["status"] = SLOT_RESERVED
                    slot["保留申请编号"] = approval_no
                    if operator:
                        slot["值班员"] = operator
                    dirty.add(SLOT_MODULE)
                    slot_reserved = True

            approval = {
                "id": approval_id,
                "status": APPROVAL_STATUS_DRAFT if draft_stage else APPROVAL_STATUS_READY,
                "pending": draft_stage,
                "abnormal": False,
                "申请编号": approval_no,
                "次序": "第二次",
                "批次次序": 2,
                **identity,
                "批号": batch,
                "肥料名称": text(values.get("肥料名称")) or text(voucher.get("肥料名称") if voucher else ""),
                "批准用量": requested,
                "单位": "公斤",
                "调整前批准": account["调整前批准"],
                "调整后剩余": account["调整后剩余"],
                "已实用量": 0,
                "待录未用量": 0,
                "施肥日期": date_str,
                "时段编号": slot_no,
                "时段": slot_name,
                "时段已保留": slot_reserved,
                "现场执行状态": "未下达",
                "现场下达时间": "",
                "负责人": text(values.get("地块负责人")) or operator,
                "值班员": operator,
                "来源结算单": text(voucher.get("结算单号") if voucher else ""),
                "办理方式": "凭地块用肥结算单",
                "备注说明": text(pick(values, REASON_FIELDS)),
                "创建时间": now_text(),
                "额度更正记录": [],
                "草稿阶段": "开始提交（等待第一张回执）" if draft_stage else "凭结算单正式办理",
            }
            approvals.append(approval)
            dirty.add(APPROVAL_MODULE)

            state = self._state_locked(rows_map, identity, batch)
        return {
            "ok": True,
            "message": (f"已凭结算单 {voucher.get('结算单号') if voucher else '（待结算）'} 办理第二次安排 "
                       f"{approval_no}：授权 {_clean(requested)} 公斤，办理时可落实额度 "
                       f"{_clean(available)} 公斤"),
            "entry": self.enrich_approval(approval),
            "approval": self.enrich_approval(approval),
            "available_at_handling": _clean(available),
            "state": state,
        }

    def complete_arrangement(self, arrangement_id: int, values: dict[str, Any]) -> dict[str, Any]:
        """把“开始提交”的第二次安排草稿凭地块用肥结算单正式办理。

        草稿阶段允许值班员先占住当日最后时段、等待第一张回执；回执出现、
        结算单生成后，在办理这一刻重新按仍可落实的额度核定（不按申请时的旧数字）。
        """
        voucher_no = text(pick(values, ["结算单号", "结算单编号", "voucher_no", "settlement_no"]))
        with unit_of_work([APPROVAL_MODULE, SLOT_MODULE, VOUCHER_MODULE, RECEIPT_MODULE,
                          ADJUSTMENT_MODULE]) as (rows_map, dirty):
            approvals = rows_map[APPROVAL_MODULE]
            approval = next((a for a in approvals if int(a.get("id", 0)) == int(arrangement_id)), None)
            if approval is None:
                raise SettlementError(f"第二次安排 {arrangement_id} 不存在")
            if approval.get("次序") != "第二次":
                raise SettlementError(f"{approval.get('申请编号')} 不是第二次施肥安排")
            if approval.get("status") == APPROVAL_STATUS_WITHDRAWN:
                raise SettlementError("已撤回的安排不能凭单办理")

            voucher = None
            if voucher_no:
                voucher = next((v for v in rows_map[VOUCHER_MODULE]
                                if text(v.get("结算单号")) == voucher_no), None)
            if voucher is None:
                linked = text(approval.get("来源结算单"))
                if linked:
                    voucher = next((v for v in rows_map[VOUCHER_MODULE]
                                    if text(v.get("结算单号")) == linked), None)
            if voucher is None:
                raise SettlementError("第二次安排必须凭地块用肥结算单办理：请先取得第一张实用回执并生成结算单")

            identity = {
                "plot_key": approval.get("plot_key") or approval.get("关联地块") or approval.get("地块编号"),
                "地块": approval.get("地块", ""),
                "关联地块": approval.get("关联地块", ""),
                "地块编号": approval.get("地块编号", ""),
            }
            batch = text(approval.get("批号"))
            if not self._same_plot(voucher, identity) or text(voucher.get("批号")) != batch:
                raise SettlementError(
                    "结算单的地块/批号与该安排不一致：回执只核对本地块和批号，西地用肥不得冲抵东地授权")
            if text(voucher.get("结算状态")) != "已结算" and row_status(voucher) != "已结算":
                raise SettlementError("结算单尚未完成结算，不能凭以办理第二次安排")

            account = self._account_locked(rows_map, identity, batch)
            requested = parse_kg(approval.get("批准用量"), field="安排用量")
            available = account["可授权余量"]  # 本草稿仍是草稿，尚未计入已正式安排
            if requested > available + 1e-9:
                raise SettlementError(
                    f"第二次安排 {_clean(requested)} 公斤超过办理时仍可落实的额度 "
                    f"{_clean(available)} 公斤（调整后剩余 {account['调整后剩余']}）")

            slot = self._slot_for_approval(rows_map[SLOT_MODULE], approval)
            if slot is None:
                slot = self._match_slot_locked(rows_map[SLOT_MODULE], approval,
                                               text(approval.get("施肥日期")))
            if slot is not None:
                if slot.get("保留状态") == SLOT_RESERVED and slot.get("保留申请编号") not in (
                        "", text(approval.get("申请编号"))):
                    raise SettlementError(
                        f"当日时段 {slot.get('时段编号')} 已被 {slot.get('保留申请编号')} 保留")
                slot["保留状态"] = SLOT_RESERVED
                slot["status"] = SLOT_RESERVED
                slot["保留申请编号"] = approval.get("申请编号")
                dirty.add(SLOT_MODULE)
                approval["时段编号"] = slot.get("时段编号")
                approval["时段"] = slot.get("时段名称")
                approval["时段已保留"] = True

            approval["status"] = APPROVAL_STATUS_READY
            approval["pending"] = False
            approval["来源结算单"] = voucher["结算单号"]
            approval["办理方式"] = "凭地块用肥结算单"
            approval["草稿阶段"] = "凭结算单正式办理"
            approval["正式办理时间"] = now_text()
            dirty.add(APPROVAL_MODULE)

            state = self._state_locked(rows_map, identity, batch)
            enriched = self.enrich_approval(approval)
        return {
            "ok": True,
            "message": (f"第二次安排 {approval['申请编号']} 已凭结算单 {voucher['结算单号']} 正式办理，"
                        f"授权 {_clean(requested)} 公斤（办理时可落实 {_clean(available)} 公斤）"),
            "entry": enriched,
            "approval": enriched,
            "available_at_handling": _clean(available),
            "state": state,
        }

    # =======================================================================
    # 查核视图
    # =======================================================================

    def plot_state(self, plot_ref: str, batch: str | None = None,
                   date: str | None = None) -> dict[str, Any]:
        plot_row = resolve_plot(plot_ref)
        identity = plot_identity(plot_row, str(plot_ref))
        with unit_of_work([APPROVAL_MODULE, RECEIPT_MODULE, VOUCHER_MODULE,
                          ADJUSTMENT_MODULE, SLOT_MODULE]) as (rows_map, _dirty):
            state = self._state_locked(rows_map, identity, batch)
            slots = rows_map[SLOT_MODULE]
            day = date or state.get("施肥日期") or today_text()
            state["slots"] = sorted(
                [dict(s) for s in slots if text(s.get("施肥日期")) == day],
                key=lambda s: int(s.get("序号", 0) or 0),
            )
            state["施肥日期"] = day
            if plot_row is not None:
                state["plot_row"] = plot_row
        return state

    def approval_detail(self, approval_id: int) -> dict[str, Any]:
        approval = self.get_approval(approval_id)
        if approval is None:
            return None  # type: ignore[return-value]
        enriched = self.enrich_approval(approval)
        receipts = [r for r in store.rows(RECEIPT_MODULE)
                    if text(r.get("申请编号")) == text(approval.get("申请编号"))
                    or (r.get("plot_key") == approval.get("plot_key")
                        and text(r.get("批号")) == text(approval.get("批号"))
                        and text(r.get("作业编号")) == text(approval.get("申请编号")))]
        vouchers = [v for v in store.rows(VOUCHER_MODULE)
                    if text(v.get("申请编号")) == text(approval.get("申请编号"))
                    or text(v.get("结算单号")) == text(approval.get("来源结算单"))]
        enriched["receipts"] = receipts
        enriched["vouchers"] = vouchers
        used = parse_kg(approval.get("已实用量", 0) or 0)
        approved = parse_kg(approval.get("批准用量", 0) or 0)
        enriched["消耗情况"] = f"本次批准 {_clean(approved)} 公斤，实用凭据累计消耗 {_clean(used)} 公斤"
        enriched["消耗是否等于批准"] = abs(used - approved) < 1e-9 and used > 0
        return enriched

    def plot_ledger_entry(self, plot_ref: str) -> dict[str, Any]:
        """地块台账“施肥安排入口”卡片数据：地块 + 各批号账户摘要。"""
        plot_row = resolve_plot(plot_ref)
        identity = plot_identity(plot_row, str(plot_ref))
        with unit_of_work([APPROVAL_MODULE, RECEIPT_MODULE, VOUCHER_MODULE,
                          ADJUSTMENT_MODULE, SLOT_MODULE]) as (rows_map, _dirty):
            approvals = [a for a in rows_map[APPROVAL_MODULE] if self._same_plot(a, identity)]
            batches = sorted({text(a.get("批号")) for a in approvals if text(a.get("批号"))})
            accounts = [self._state_locked(rows_map, identity, b) for b in batches]
            latest_voucher = next(
                (dict(v) for v in sorted(rows_map[VOUCHER_MODULE],
                                         key=lambda v: int(v.get("id", 0)), reverse=True)
                 if self._same_plot(v, identity)),
                None,
            )
            day = today_text()
            day_slots = sorted([dict(s) for s in rows_map[SLOT_MODULE]
                               if text(s.get("施肥日期")) == day],
                              key=lambda s: int(s.get("序号", 0) or 0))
        return {
            "plot": plot_row,
            "identity": identity,
            "accounts": accounts,
            "latest_voucher": latest_voucher,
            "today_slots": day_slots,
            "entry_label": "施肥安排",
            "can_arrange": bool(latest_voucher is not None or accounts),
        }

    # =======================================================================
    # 内部记账工具（在工作单元内调用）
    # =======================================================================

    def _identity_for(self, plot_ref: str, _unused: Any) -> dict[str, str]:
        return plot_identity(resolve_plot(plot_ref), str(plot_ref))

    @staticmethod
    def _same_plot(row: dict[str, Any], identity: dict[str, str]) -> bool:
        if row.get("plot_key") and identity.get("plot_key") and row.get("plot_key") == identity["plot_key"]:
            return True
        if identity.get("关联地块") and text(row.get("关联地块")) == identity["关联地块"]:
            return True
        if identity.get("地块编号") and text(row.get("地块编号")) == identity["地块编号"]:
            return True
        if identity.get("地块") and text(row.get("地块")) == identity["地块"]:
            return True
        return False

    @staticmethod
    def _receipt_fingerprint(plot_key: str, batch: str, approval_ref: str,
                             qty: int | float, date_str: str,
                             site_order: str, operator: str) -> str:
        raw = "|".join([
            text(plot_key), text(batch), text(approval_ref), _qty_key(qty),
            text(date_str), text(site_order), text(operator),
        ])
        import hashlib
        return "fp-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _voucher_key(plot_key: str, batch: str, approval: dict[str, Any] | None) -> str:
        op_ref = ""
        if approval is not None:
            op_ref = text(approval.get("申请编号")) or text(approval.get("作业编号"))
        return f"{plot_key}::{batch}::{op_ref}"

    def _find_approval_locked(self, approvals: list[dict[str, Any]],
                              no: str | None = None, approval_id: int | None = None,
                              identity: dict[str, str] | None = None,
                              batch: str | None = None) -> dict[str, Any] | None:
        if approval_id is not None:
            return next((a for a in approvals if int(a.get("id", 0)) == int(approval_id)), None)
        if no:
            hit = next((a for a in approvals if text(a.get("申请编号")) == text(no)
                        or str(a.get("id")) == str(no)), None)
            if hit is not None:
                return hit
        if identity is not None and batch is not None:
            matches = [a for a in approvals
                       if self._same_plot(a, identity) and text(a.get("批号")) == text(batch)
                       and a.get("status") != APPROVAL_STATUS_WITHDRAWN]
            if matches:
                # 回执默认核对到该地块+批号最早的第一次批准（同次作业）
                first = [a for a in matches if a.get("次序") == "第一次"]
                pool = first or matches
                return sorted(pool, key=lambda a: int(a.get("id", 0)))[0]
        return None

    def _match_approval_locked(self, approvals, identity, batch, approval_ref) -> dict[str, Any] | None:
        if approval_ref:
            hit = self._find_approval_locked(approvals, no=approval_ref)
            if hit is not None and self._same_plot(hit, identity) and text(hit.get("批号")) == text(batch):
                return hit
            # 引用了编号但对不上地块/批号时，不允许跨地块冲抵：按地块+批号重新匹配
        return self._find_approval_locked(approvals, identity=identity, batch=batch)

    @staticmethod
    def _match_slot_locked(slots: list[dict[str, Any]], values: dict[str, Any],
                           date_str: str) -> dict[str, Any] | None:
        slot_ref = text(pick(values, SLOT_REF_FIELDS))
        if slot_ref:
            hit = next((s for s in slots if text(s.get("时段编号")) == slot_ref
                        or str(s.get("id")) == slot_ref), None)
            if hit is not None:
                return hit
        name = text(pick(values, SLOT_NAME_FIELDS))
        if name:
            hit = next((s for s in slots if text(s.get("时段名称")) == name
                        or text(s.get("时段")) == name), None)
            if hit is not None:
                return hit
        return None

    @staticmethod
    def _slot_for_approval(slots: list[dict[str, Any]], approval: dict[str, Any]) -> dict[str, Any] | None:
        no = text(approval.get("时段编号"))
        if no:
            hit = next((s for s in slots if text(s.get("时段编号")) == no), None)
            if hit is not None:
                return hit
        return next((s for s in slots if text(s.get("保留申请编号")) == text(approval.get("申请编号"))), None)

    def _upsert_voucher_locked(self, vouchers: list[dict[str, Any]], receipt: dict[str, Any],
                                approval: dict[str, Any] | None, rows_map: dict[str, list],
                                dirty: set[str]) -> dict[str, Any]:
        key = self._voucher_key(receipt.get("plot_key") or receipt.get("关联地块") or receipt.get("地块编号"),
                                text(receipt.get("批号")), approval)
        voucher = next((v for v in vouchers if v.get("凭证键") == key), None)
        qty = parse_kg(receipt.get("实际用量"), field="实际用量")
        if voucher is None:
            vid = next_id(vouchers)
            date_str = text(receipt.get("施肥日期")) or today_text()
            voucher = {
                "id": vid,
                "status": "已结算",
                "pending": False,
                "abnormal": False,
                "结算单号": make_no("FSET", vid, date_str),
                "凭证键": key,
                "地块": receipt.get("地块"),
                "plot_key": receipt.get("plot_key"),
                "关联地块": receipt.get("关联地块"),
                "地块编号": receipt.get("地块编号"),
                "批号": receipt.get("批号"),
                "肥料名称": (approval or {}).get("肥料名称", ""),
                "作业编号": receipt.get("作业编号") or (approval or {}).get("申请编号", ""),
                "申请编号": receipt.get("申请编号") or (approval or {}).get("申请编号", ""),
                "回执编号": receipt.get("回执编号"),
                "回执编号列表": [receipt.get("回执编号")],
                "实用量": _clean(qty),
                "单位": "公斤",
                "结算状态": "已结算",
                "结算时间": now_text(),
                "结算日期": date_str,
                "负责人": receipt.get("操作人") or (approval or {}).get("负责人", ""),
                "可恢复": True,
                "重进可对账": True,
                "备注说明": "现场实用回执核对本地块与批号后自动生成；断网重进仍可按结算单号查核",
            }
            vouchers.append(voucher)
        else:
            nos = voucher.setdefault("回执编号列表", [])
            if receipt.get("回执编号") not in nos:
                nos.append(receipt.get("回执编号"))
                voucher["回执编号"] = nos[0]
        # 先把本回执挂到结算单，再按全部已结算回执重算，保证同次作业多回执不重不漏。
        receipt["结算单号"] = voucher["结算单号"]
        counted = [r for r in rows_map[RECEIPT_MODULE]
                   if text(r.get("结算单号")) == text(voucher["结算单号"])
                   and row_status(r) in COUNTED_RECEIPT_STATUS]
        total = sum(parse_kg(r.get("实际用量", 0)) for r in counted)
        voucher["实用量"] = _clean(total)
        voucher["结算状态"] = "已结算"
        voucher["status"] = "已结算"
        voucher["结算时间"] = now_text()
        dirty.add(VOUCHER_MODULE)
        return dict(voucher)

    @staticmethod
    def _sum_counted_receipts(receipts: list[dict[str, Any]], *, plot_key: str,
                              batch: str) -> int | float:
        total = 0.0
        for r in receipts:
            if row_status(r) not in COUNTED_RECEIPT_STATUS or r.get("实用凭据") is False:
                continue
            rk = r.get("plot_key") or r.get("关联地块") or r.get("地块编号")
            if text(rk) == text(plot_key) and text(r.get("批号")) == text(batch):
                total += parse_kg(r.get("实际用量", 0))
        return _clean(total)

    @staticmethod
    def _sum_approval_usage(receipts: list[dict[str, Any]],
                           approval: dict[str, Any] | None) -> int | float:
        """归集到某一笔批准（同次作业）的已结算实用量；待录草稿不计。"""
        if approval is None:
            return 0
        approval_no = text(approval.get("申请编号"))
        voucher_no = text(approval.get("来源结算单"))
        total = 0.0
        for r in receipts:
            if row_status(r) not in COUNTED_RECEIPT_STATUS or r.get("实用凭据") is False:
                continue
            linked = (approval_no and text(r.get("申请编号")) == approval_no) or (
                voucher_no and text(r.get("结算单号")) == voucher_no)
            if linked:
                total += parse_kg(r.get("实际用量", 0))
        return _clean(total)

    def _account_locked(self, rows_map: dict[str, list[dict[str, Any]]],
                        identity: dict[str, str], batch: str) -> dict[str, Any]:
        approvals = rows_map[APPROVAL_MODULE]
        receipts = rows_map[RECEIPT_MODULE]
        adjustments = rows_map.get(ADJUSTMENT_MODULE) or store.rows(ADJUSTMENT_MODULE)
        scope_approvals = [a for a in approvals if self._same_plot(a, identity)
                           and text(a.get("批号")) == text(batch)
                           and a.get("status") != APPROVAL_STATUS_WITHDRAWN]
        original = next((a for a in scope_approvals if a.get("次序") == "第一次"), None)
        if original is None and scope_approvals:
            original = sorted(scope_approvals, key=lambda a: int(a.get("id", 0)))[0]

        approved = parse_kg(original.get("批准用量", 0)) if original else 0
        adjusted_value = original.get("调整后剩余") if original else None
        adjusted = parse_kg(adjusted_value, field="调整后剩余") if adjusted_value not in (None, "") else None

        total_used = self._sum_counted_receipts(receipts, plot_key=identity["plot_key"], batch=batch)
        # 有第一次批准时，“使用量”对应该批准同次作业的结算口径（第二次作业挂第二次批准）；
        # 该地块+批号没有批准单时（例如西地只来回执做隔离核对），使用量即全部已结算回执。
        used = self._sum_approval_usage(receipts, original) if original is not None else total_used
        pending_unused = _clean(sum(
            parse_kg(r.get("实际用量", 0))
            for r in receipts
            if self._same_plot(r, identity) and text(r.get("批号")) == text(batch)
            and (row_status(r) in DRAFT_RECEIPT_STATUS or r.get("实用凭据") is False)
        ))
        formal_second = [a for a in scope_approvals if a.get("次序") == "第二次"
                         and a.get("status") != APPROVAL_STATUS_DRAFT]
        arranged = _clean(sum(parse_kg(a.get("批准用量", 0)) for a in formal_second))
        draft_second = _clean(sum(
            parse_kg(a.get("批准用量", 0)) for a in scope_approvals
            if a.get("次序") == "第二次" and a.get("status") == APPROVAL_STATUS_DRAFT))

        if adjusted is not None:
            base_remaining = adjusted
        else:
            base_remaining = _clean(max(approved - used, 0))
        available = _clean(max(base_remaining - arranged, 0))

        latest_adjustment = next(
            (a for a in sorted(adjustments, key=lambda x: int(x.get("id", 0)), reverse=True)
             if self._same_plot(a, identity) and text(a.get("批号")) == text(batch)),
            None,
        )
        vouchers = [v for v in rows_map[VOUCHER_MODULE]
                    if self._same_plot(v, identity) and text(v.get("批号")) == text(batch)]
        latest_voucher = sorted(vouchers, key=lambda v: int(v.get("id", 0)), reverse=True)[0] if vouchers else None

        return {
            "地块": identity["地块"],
            "plot_key": identity["plot_key"],
            "关联地块": identity["关联地块"],
            "地块编号": identity["地块编号"],
            "批号": batch,
            "调整前批准": _clean(approved),
            "批准用量": _clean(approved),
            # 以下三个数字对应“本次（第一次）批准 + 同次作业结算”，可分别查核；
            # 第二次作业的用量挂在第二次批准上，不计入这三个口径。
            "使用量": used,
            "已实用量": used,
            "实际使用量": used,
            "累计使用量": total_used,
            "待录未用量": pending_unused,
            "调整后剩余": adjusted if adjusted is not None else base_remaining,
            "已更正": adjusted is not None,
            "最近更正": latest_adjustment,
            "已安排用量": arranged,
            "草稿安排用量": draft_second,
            "可授权余量": available,
            "办理时可落实量": available,
            "结算状态": "已结算" if latest_voucher else "待现场落单",
            "结算单": dict(latest_voucher) if latest_voucher else None,
        }

    def _state_locked(self, rows_map: dict[str, list[dict[str, Any]]],
                      identity: dict[str, str], batch: str | None) -> dict[str, Any]:
        if batch:
            account = self._account_locked(rows_map, identity, batch)
        else:
            batches = sorted({text(a.get("批号")) for a in rows_map[APPROVAL_MODULE]
                               if self._same_plot(a, identity) and text(a.get("批号"))})
            account = {
                "地块": identity["地块"], "plot_key": identity["plot_key"],
                "批号": None, "批次账户": [self._account_locked(rows_map, identity, b) for b in batches],
            }
        approvals = [dict(a) for a in rows_map[APPROVAL_MODULE] if self._same_plot(a, identity)
                     and (not batch or text(a.get("批号")) == text(batch))]
        receipts = [dict(r) for r in rows_map[RECEIPT_MODULE] if self._same_plot(r, identity)
                    and (not batch or text(r.get("批号")) == text(batch))]
        adjustments = [dict(a) for a in (rows_map.get(ADJUSTMENT_MODULE) or [])
                       if self._same_plot(a, identity)
                       and (not batch or text(a.get("批号")) == text(batch))]
        vouchers = [dict(v) for v in rows_map[VOUCHER_MODULE] if self._same_plot(v, identity)
                    and (not batch or text(v.get("批号")) == text(batch))]
        return {
            **account,
            "approvals": sorted(approvals, key=lambda a: int(a.get("id", 0))),
            "receipts": sorted(receipts, key=lambda r: int(r.get("id", 0))),
            "adjustments": sorted(adjustments, key=lambda a: int(a.get("id", 0))),
            "vouchers": sorted(vouchers, key=lambda v: int(v.get("id", 0))),
        }

    def _duplicate_receipt_result(self, existing: dict[str, Any],
                                   rows_map: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        identity = {
            "plot_key": existing.get("plot_key") or existing.get("关联地块") or existing.get("地块编号"),
            "地块": existing.get("地块", ""), "关联地块": existing.get("关联地块", ""),
            "地块编号": existing.get("地块编号", ""),
        }
        voucher = next((v for v in rows_map[VOUCHER_MODULE]
                        if text(v.get("结算单号")) == text(existing.get("结算单号"))), None)
        state = self._state_locked(rows_map, identity, text(existing.get("批号")))
        return {
            "ok": True,
            "duplicate": True,
            "message": f"回执 {existing.get('回执编号')} 已结算过，重提只结算一次，未重复累计用量",
            "receipt": dict(existing),
            "settlement": dict(voucher) if voucher else None,
            "state": state,
        }

    @staticmethod
    def enrich_approval(approval: dict[str, Any]) -> dict[str, Any]:
        """补充时段保留 / 现场执行可下达等查核标志。"""
        result = dict(approval)
        slot = next((s for s in store.rows(SLOT_MODULE)
                     if text(s.get("时段编号")) == text(approval.get("时段编号"))
                     or text(s.get("保留申请编号")) == text(approval.get("申请编号"))), None)
        slot_reserved = bool(slot and slot.get("保留状态") == SLOT_RESERVED) or bool(approval.get("时段已保留"))
        result["时段保留"] = dict(slot) if slot else None
        result["时段已保留"] = slot_reserved
        issued = approval.get("现场执行状态") == "已下达"
        result["现场执行已下达"] = issued
        result["可下达现场执行"] = (
            approval.get("status") != APPROVAL_STATUS_WITHDRAWN
            and not issued
            and (not approval.get("时段编号") or slot_reserved)
        )
        result["结算待落单"] = not any(
            text(v.get("申请编号")) == text(approval.get("申请编号"))
            for v in store.rows(VOUCHER_MODULE)
        )
        return result


def _clean(value: Any) -> int | float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if abs(number - round(number)) < 1e-9:
        return int(round(number))
    return round(number, 3)


def _qty_key(qty: int | float) -> str:
    return str(_clean(qty))


# ---------------------------------------------------------------------------
# 其余四个结算域模块的通用服务（复用统一资源接口做列表/登记/动作）
# ---------------------------------------------------------------------------

class FertApprovalService(BaseModuleService):
    MODULE = APPROVAL_MODULE
    ENTITY = "施肥批准安排"
    LIST_FIELDS = [
        "申请编号", "次序", "地块", "关联地块", "地块编号", "批号", "肥料名称",
        "批准用量", "调整前批准", "调整后剩余", "已实用量", "施肥日期",
        "时段编号", "时段", "时段已保留", "现场执行状态", "负责人", "值班员",
        "来源结算单", "备注说明",
    ]
    REQUIRED_FIELDS = ["申请编号", "地块", "批号", "批准用量"]
    STATUS_ORDER = ["草稿", "待下达", "已下达", "已结算", "已撤回"]
    ACTION_RULES = {"下达现场执行": "已下达", "登记批准": "待下达", "撤回安排": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回安排"]


class FertReceiptService(BaseModuleService):
    MODULE = RECEIPT_MODULE
    ENTITY = "结算施肥回执"
    LIST_FIELDS = [
        "回执编号", "地块", "关联地块", "地块编号", "批号", "实际用量", "使用量", "单位",
        "施肥日期", "作业编号", "申请编号", "操作人", "状态", "来源", "实用凭据",
        "结算单号", "备注说明",
    ]
    REQUIRED_FIELDS = ["回执编号", "地块", "批号", "实际用量"]
    STATUS_ORDER = ["待录", "已回执", "已结算", "已撤回"]
    ACTION_RULES = {"上报回执": "已回执", "确认结算": "已结算", "撤回回执": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回回执"]


class FertAdjustmentService(BaseModuleService):
    MODULE = ADJUSTMENT_MODULE
    ENTITY = "额度更正记录"
    LIST_FIELDS = [
        "调整单号", "申请编号", "地块", "关联地块", "批号", "调整前批准", "批准用量",
        "调整前剩余", "更正后剩余", "核减数量", "系统已实用量", "负责人", "调整时间",
        "更正原因",
    ]
    REQUIRED_FIELDS = ["调整单号", "地块", "批号", "更正后剩余"]
    STATUS_ORDER = ["待更正", "已更正", "已作废"]
    ACTION_RULES = {"确认更正": "已更正", "作废更正": "已作废"}
    NEGATIVE_ACTIONS = ["作废更正"]


class FertSlotService(BaseModuleService):
    MODULE = SLOT_MODULE
    ENTITY = "施肥时段"
    LIST_FIELDS = [
        "时段编号", "施肥日期", "时段名称", "时段", "开始时间", "结束时间", "序号",
        "保留状态", "status", "保留申请编号", "值班员", "负责人", "备注说明",
    ]
    REQUIRED_FIELDS = ["时段编号", "施肥日期", "时段名称"]
    STATUS_ORDER = ["空闲", "已保留", "已执行", "已取消"]
    ACTION_RULES = {"保留时段": "已保留", "释放时段": "空闲", "取消时段": "已取消"}
    NEGATIVE_ACTIONS = ["取消时段"]


# 单例：路由层与脚本统一使用
settlement_service = FertilizerSettlementService()
