"""施肥结算域的回归测试：直接驱动领域服务，覆盖任务叙述中的全部硬性规则。

测试使用独立临时 sqlite 库，并把服务模块引用的 store 临时替换为该库，
结束后还原，因此与同一进程中收集的其他测试互不干扰。

运行（在 backend 目录）：
    .venv/bin/python -m unittest tests.test_fertilizer_settlement -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import base as base_mod  # noqa: E402
from app.services import fertilizer_settlement as fs_mod  # noqa: E402
from app.services import service_for  # noqa: E402
from app.store import Store  # noqa: E402


class FertilizerSettlementRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp_dir = tempfile.mkdtemp(prefix="fert-settlement-test-")
        cls._db_path = str(Path(cls._tmp_dir) / "test-workbench.sqlite3")
        os.environ["WORKBENCH_DB"] = cls._db_path
        cls.temp_store = Store()
        cls._orig_fs_store = fs_mod.store
        cls._orig_base_store = base_mod.store
        fs_mod.store = cls.temp_store
        base_mod.store = cls.temp_store

        cls.svc = fs_mod.settlement_service
        plot_service = service_for("plot")
        east, missing = plot_service.create_entry({
            "地块编号": "东地", "登记编号": "T-PLOT-EAST", "面积亩数": "12.0",
            "土壤类型": "黄绵土", "负责人": "周田", "备注说明": "测试东地"})
        assert east is not None, missing
        west, missing = plot_service.create_entry({
            "地块编号": "西地", "登记编号": "T-PLOT-WEST", "面积亩数": "9.0",
            "土壤类型": "黑垆土", "负责人": "李西", "备注说明": "测试西地"})
        assert west is not None, missing
        cls.batch = "T-BATCH-001"
        cls.svc.create_slot({"施肥日期": "2026-12-05", "时段编号": "T-SLOT-LAST",
                            "时段名称": "当日最后施肥时段", "序号": 4, "值班员": "陈值"})
        cls.svc.create_slot({"施肥日期": "2026-12-05", "时段编号": "T-SLOT-AM",
                            "时段名称": "上午时段", "序号": 1, "值班员": "周田"})

    @classmethod
    def tearDownClass(cls) -> None:
        fs_mod.store = cls._orig_fs_store
        base_mod.store = cls._orig_base_store
        try:
            os.remove(cls._db_path)
        except OSError:
            pass

    def test_full_narrative_rules(self) -> None:
        svc = self.svc
        batch = self.batch

        # 1) 东地第一次批准 18kg，保留上午时段
        a1 = svc.create_approval({
            "申请编号": "T-FAPP-EAST-01", "地块": "东地", "批号": batch,
            "批准用量": 18, "施肥日期": "2026-12-05",
            "时段编号": "T-SLOT-AM", "负责人": "周田"})
        self.assertEqual(a1["批准用量"], 18)
        self.assertEqual(a1["调整前批准"], 18)
        self.assertTrue(a1["时段已保留"])
        self.assertTrue(a1["可下达现场执行"])
        svc.issue_field_execution(a1["id"], {})

        # 2) 负责人把剩余额度更正到 5kg
        adj = svc.adjust_quota(a1["id"], {"调整后剩余": 5, "负责人": "周田", "原因": "盘点核减"})
        self.assertEqual(adj["adjustment"]["调整前批准"], 18)
        self.assertEqual(adj["adjustment"]["更正后剩余"], 5)
        self.assertEqual(adj["approval"]["调整后剩余"], 5)

        # 3) 值班员在最后时段开始第二次安排（草稿，等第一张回执）
        draft2 = svc.arrange_second({
            "申请编号": "T-FAPP-EAST-02", "地块": "东地", "批号": batch,
            "安排用量": 5, "施肥日期": "2026-12-05", "时段编号": "T-SLOT-LAST",
            "值班员": "陈值", "草稿": True, "开始提交": True})
        a2_draft = draft2["entry"]
        self.assertEqual(a2_draft["status"], "草稿")
        self.assertTrue(a2_draft["时段已保留"])
        self.assertEqual(draft2["state"]["可授权余量"], 5)

        # 4) 待录未用记录不得冒充实用（自定义草稿 + 通用模块草稿各一张）
        pending = svc.submit_receipt({
            "回执编号": "T-RCV-PENDING", "地块": "东地", "批号": batch,
            "实际用量": 7, "状态": "待录"})
        self.assertTrue(pending["draft"])
        generic_receipt, missing = service_for("fert_receipt").create_entry({
            "回执编号": "T-RCV-GENERIC", "地块": "东地", "批号": batch, "实际用量": "9"})
        self.assertIsNotNone(generic_receipt, missing)
        state = svc.plot_state("东地", batch)
        self.assertEqual(state["使用量"], 0)
        self.assertEqual(state["待录未用量"], 16)

        # 5) 西地同批号回执不得冲抵东地
        west_rcv = svc.submit_receipt({
            "回执编号": "T-RCV-WEST", "地块": "西地", "批号": batch, "实际用量": 9})
        self.assertEqual(west_rcv["state"]["使用量"], 9)
        self.assertEqual(svc.plot_state("东地", batch)["使用量"], 0)

        # 6) 东地 9kg 实用回执补传，生成结算单；三个数字分别查核
        payload9 = {"回执编号": "T-RCV-EAST-001", "地块": "东地", "批号": batch,
                    "实际用量": 9, "施肥日期": "2026-12-05",
                    "申请编号": "T-FAPP-EAST-01", "操作人": "周田"}
        r1 = svc.submit_receipt(payload9)
        self.assertFalse(r1["duplicate"])
        v1_no = r1["settlement"]["结算单号"]
        self.assertEqual(r1["settlement"]["实用量"], 9)
        st = r1["state"]
        self.assertEqual(st["使用量"], 9)
        self.assertEqual(st["调整前批准"], 18)
        self.assertEqual(st["调整后剩余"], 5)
        self.assertEqual(st["待录未用量"], 16)

        # 7) 重提只结算一次：编号幂等 + 内容指纹幂等
        r_dup_no = svc.submit_receipt(payload9)
        self.assertTrue(r_dup_no["duplicate"])
        self.assertEqual(r_dup_no["state"]["使用量"], 9)
        retry = dict(payload9)
        retry["回执编号"] = "T-RCV-EAST-RETRY"
        r_dup_fp = svc.submit_receipt(retry)
        self.assertTrue(r_dup_fp["duplicate"])
        self.assertEqual(r_dup_fp["receipt"]["回执编号"], "T-RCV-EAST-001")
        east_receipts = [r for r in svc.list_receipts("东地", batch)
                         if fs_mod.row_status(r) in fs_mod.COUNTED_RECEIPT_STATUS]
        self.assertEqual(len(east_receipts), 1)
        self.assertEqual(svc.get_voucher_by_no(v1_no)["实用量"], 9)

        # 8) 跨地块结算单不能办东地安排；超办理时额度被拒
        west_voucher_no = west_rcv["settlement"]["结算单号"]
        with self.assertRaises(fs_mod.SettlementError):
            svc.arrange_second({"结算单号": west_voucher_no, "地块": "东地", "批号": batch,
                                "安排用量": 5, "时段编号": "T-SLOT-AM"})
        with self.assertRaises(fs_mod.SettlementError):
            svc.arrange_second({"结算单号": v1_no, "地块": "东地", "批号": batch,
                                "安排用量": 6, "时段编号": "T-SLOT-AM"})

        # 9) 草稿第二次安排凭东地结算单正式办理，办理时核定 5kg
        done = svc.complete_arrangement(a2_draft["id"], {"结算单号": v1_no})
        self.assertTrue(done["ok"])
        self.assertEqual(done["available_at_handling"], 5)
        a2 = done["entry"]
        self.assertEqual(a2["status"], "待下达")
        self.assertEqual(a2["来源结算单"], v1_no)
        self.assertEqual(done["state"]["已安排用量"], 5)
        self.assertEqual(done["state"]["可授权余量"], 0)
        svc.issue_field_execution(a2["id"], {})

        # 10) 第二次 5kg 实用凭据出现：本次批准恰好消耗 5kg
        r2 = svc.submit_receipt({
            "回执编号": "T-RCV-EAST-002", "地块": "东地", "批号": batch,
            "实际用量": 5, "施肥日期": "2026-12-05",
            "申请编号": "T-FAPP-EAST-02", "操作人": "陈值"})
        self.assertEqual(r2["settlement"]["实用量"], 5)
        detail2 = svc.approval_detail(a2["id"])
        self.assertEqual(detail2["批准用量"], 5)
        self.assertEqual(detail2["已实用量"], 5)
        self.assertTrue(detail2["消耗是否等于批准"])
        detail1 = svc.approval_detail(a1["id"])
        self.assertEqual(detail1["已实用量"], 9)
        final_state = svc.plot_state("东地", batch)
        self.assertEqual(final_state["使用量"], 9)
        self.assertEqual(final_state["累计使用量"], 14)
        self.assertEqual(sorted(v["实用量"] for v in svc.list_vouchers("东地", batch)), [5, 9])

        # 11) 模拟重新进入：同一数据库文件新建 Store（新进程视角），账仍对得上
        fresh_store = Store()  # WORKBENCH_DB 仍指向本测试临时库
        fs_mod.store = fresh_store
        try:
            restarted = fs_mod.settlement_service.plot_state("东地", batch)
            self.assertEqual(restarted["调整前批准"], 18)
            self.assertEqual(restarted["使用量"], 9)
            self.assertEqual(restarted["调整后剩余"], 5)
            self.assertEqual(fs_mod.settlement_service.approval_detail(a2["id"])["已实用量"], 5)
            west_after = fs_mod.settlement_service.plot_state("西地", batch)
            self.assertEqual(west_after["使用量"], 9)
        finally:
            fs_mod.store = self.temp_store


if __name__ == "__main__":
    unittest.main(verbosity=2)
