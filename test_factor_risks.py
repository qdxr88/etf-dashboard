import unittest
from datetime import date
from unittest.mock import patch

import factor_risks as fr


class FactorReviewTest(unittest.TestCase):
    row = dict(code="000001", ts_code="000001.SZ", name="示例")
    today = date(2026, 12, 31)

    def run_review(self, notices=(), **values):
        data = dict(
            pledge_stat=[dict(end_date="20261225", pledge_ratio=12)],
            fina_indicator=[dict(end_date="20260930", ann_date="20261029",
                                 netprofit_yoy=-36, q_netprofit_yoy=-41)],
        )
        data.update(values)

        def fetch(name, params, fields):
            if name == "share_float":
                return [r for r in data.get(name, []) if r["float_date"] == params["float_date"]]
            return data.get(name, [])

        with patch.object(fr.sr, "announcements", return_value={"000001": notices}):
            return fr.review([self.row], self.today, fetch)["000001"]

    def test_loss_and_revenue_alone(self):
        risks, notes, _, _ = self.run_review(
            [dict(title="预计亏损及业绩预亏公告", day="2026-12-01")],
            fina_indicator=[dict(end_date="20260930", ann_date="20261028", netprofit_yoy=-10,
                                 q_netprofit_yoy=-20, netprofit=-200, tr_yoy=-80)])
        self.assertFalse(risks)
        self.assertFalse(notes)

    def test_uncertain_cycle_fx_and_negation(self):
        for cause in ("行业处于周期底部，需求低迷", "主要系汇兑损失", "不存在主要客户流失导致的下滑", ""):
            risks, notes, _, _ = self.run_review(forecast=[dict(end_date="20260930", ann_date="20261001",
                                                         change_reason=cause)])
            self.assertFalse(risks)
            self.assertTrue(notes)

    def test_operating_and_period_match(self):
        for title in ("2026年三季度报告", "2026年第三季度报告"):
            with patch.object(fr.sr, "content", return_value="归母净利润下降主要系核心客户流失导致。"):
                risks, _, _, _ = self.run_review([dict(title=title, day="2026-10-29")])
                self.assertEqual(risks[0]["kind"], "自身经营恶化")
        risks, _, _, _ = self.run_review(forecast=[dict(end_date="20260630", ann_date="20260701",
                                                  change_reason="主要系核心客户流失")])
        self.assertFalse(risks)

    def test_pledge_and_unavailable(self):
        risks, _, _, _ = self.run_review(pledge_stat=[dict(end_date="20261231", pledge_ratio=30)])
        self.assertEqual(risks[0]["kind"], "高质押风险")
        risks, notes, _, _ = self.run_review(pledge_stat=[])
        self.assertFalse(risks)
        self.assertIn("暂无质押比例", notes)

    def test_small_reductions_are_informational_only(self):
        for ratio in (.0565, .9999):
            risks, notes, tips, _ = self.run_review(
                stk_holdertrade=[dict(ts_code="000001.SZ", ann_date="20261218", in_de="DE", change_ratio=ratio)],
                fina_indicator=[dict(end_date="20260930", ann_date="20261029", netprofit_yoy=5)])
            self.assertEqual((risks, notes), ([], []))
            self.assertIn(f"{ratio}%", tips[0])

    def test_plan_and_transaction_are_not_added(self):
        plan = dict(pct=.8, detail="计划减持 0.8%")
        actual = dict(pct=.6, detail="累计减持 0.6%")
        risk, tips = fr.classify_reductions([plan], actual)
        self.assertIsNone(risk)
        self.assertEqual(len(tips), 2)
        self.assertEqual(fr.classify_reductions([plan], dict(actual, pct=1))[0]["pct"], 1)
        self.assertEqual(fr.classify_reductions([dict(plan, pct=1)], actual)[0]["pct"], 1)

    def test_cumulative_limit_and_independent_risks(self):
        trade = dict(ts_code="000001.SZ", ann_date="20261218", in_de="DE", change_ratio=.6)
        risks, _, tips, _ = self.run_review(stk_holdertrade=[trade, dict(trade, change_ratio=.4)])
        self.assertEqual(risks[0]["pct"], 1)
        self.assertFalse(tips)
        risks, _, tips, _ = self.run_review(stk_holdertrade=[trade],
                                        share_float=[dict(ts_code="000001.SZ", float_date="20270105")])
        self.assertEqual([r["kind"] for r in risks], ["限售股解禁"])
        self.assertTrue(tips)

    def test_unlock_limit_is_per_day_before_display_rounding(self):
        event = dict(ts_code="000001.SZ", float_date="20270107", float_ratio=.0999)
        risks, _, _, tips = self.run_review(share_float=[event])
        self.assertFalse(risks)
        self.assertIn("0.0999%", tips[0])
        risks, _, _, tips = self.run_review(share_float=[
            event, dict(event, float_ratio=.0001),
            dict(event, float_date="20270108", float_ratio=.0144)])
        self.assertEqual([(r["day"], r["pct"]) for r in risks], [("2027-01-07", .1)])
        self.assertIn("0.0144%", tips[0])

    def test_unlock_notice_and_records_do_not_double_count(self):
        notice = dict(day="2027-01-07", pct=None, detail="解禁公告")
        recorded = dict(notice, pct=.0144, detail="同日合计 0.0144%")
        self.assertEqual(fr.classify_unlocks([notice], [recorded]), ([], [recorded["detail"]]))
        self.assertEqual(fr.classify_unlocks([notice], []), ([notice], []))

    def test_reduction_and_unlock_window(self):
        risks, _, _, _ = self.run_review(
            stk_holdertrade=[dict(ts_code="000001.SZ", ann_date="20261201", in_de="DE", change_ratio=1.0)],
            share_float=[dict(ts_code="000001.SZ", float_date="20270130")])
        self.assertEqual({r["kind"] for r in risks}, {"减持公告", "限售股解禁"})
        risks, _, _, _ = self.run_review(
            stk_holdertrade=[dict(ts_code="000001.SZ", ann_date="20261130", in_de="DE", change_ratio=1.0)],
            share_float=[dict(ts_code="000001.SZ", float_date="20270131")])
        self.assertFalse(risks)


if __name__ == "__main__":
    unittest.main()
