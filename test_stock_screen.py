import unittest
from datetime import date, datetime
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

import duckhead_screen
import duckhead_metrics
import etf_dashboard
import flow_history
import stock_risks
import stock_screen
from etf_analysis import CHINA_TIME
from stock_screen import (apply_selection, check_turnover, download, macd_contraction,
                          ranking, recent_double_top, signals, selected_rows)
from stock_patterns import weekly_cross


def screen(closes, volumes=(), opens=None):
    days = pd.bdate_range(end="2026-12-25", periods=len(closes)).strftime("%Y-%m-%d")
    bars = [[day, o, c, max(o, c), min(o, c)]
            for day, o, c in zip(days, opens or closes, closes)]
    return signals(bars, dict(zip(days[-len(volumes):], volumes)), "600123")


class StockScreenTest(unittest.TestCase):
    def test_persistent_outflow(self):
        def excluded(*values):
            return duckhead_metrics.persistent_outflow(
                [(str(i), v) for i, v in enumerate(values)], "4")

        self.assertTrue(excluded(-5, 0.1, -1, -2, -1))
        self.assertTrue(excluded(1, 1, -2, -2, -2))
        self.assertFalse(excluded(-1, 8, -1, -1, -1))
        self.assertFalse(excluded(-1, 4, -1, -1, -1))
        self.assertFalse(excluded(-1, None, -1, -1, -1))
        self.assertFalse(excluded(-5, 1, -1, 1, -2))
        self.assertFalse(excluded(-1, -1, -1))

    def test_historical_support_alone_does_not_qualify(self):
        row = screen([120]*110+[100]+[115]*9+[103])
        apply_selection(row, row["date"])
        self.assertFalse(row["patterns"])
        self.assertFalse(row["pick"])

    def test_five_ranking_pages(self):
        def page(url, json, timeout):
            offset = 100*(json["pageNum"]-1)
            rows = [dict(stockNo=f"{i:06d}", mainMoney=1000-i) for i in range(offset, offset+100)]
            response = Mock()
            response.json.return_value = {"data": dict(endDate="2026-12-25", actualDays=json["days"], list=rows)}
            return response

        with patch("stock_screen.requests.post", side_effect=page) as post:
            for days in (1, 3):
                _, rows = ranking(days)
                self.assertEqual(len(rows), 500)
                self.assertEqual(rows[-1]["stockNo"], "000499")
            self.assertEqual(post.call_count, 10)

    def test_three_year_download_boundaries(self):
        start, end = date(2023, 12, 25), date(2026, 12, 25)
        dates = pd.bdate_range("2023-12-22", "2026-12-28")
        quotes = pd.DataFrame({"日期":dates, "开盘":10, "收盘":11, "最高":11, "最低":10, "成交量":200})
        with patch("stock_screen.tencent_daily", return_value=quotes) as source:
            result = download("002268", end, start, False)
        self.assertGreaterEqual(source.call_args.kwargs["count"], 780)
        self.assertEqual(result["adjusted"][0][0], str(start))
        self.assertEqual(result["adjusted"][-1][0], str(end))
        self.assertEqual(len(result["volume"]), len(dates)-2)

    def test_beijing_daily_adjustment(self):
        prices, factors = Mock(), Mock()
        prices.json.return_value = [
            dict(day="2024-01-02", open=20, close=20, high=21, low=19, volume=50000),
            dict(day="2026-12-25", open=10, close=11, high=12, low=10, volume=60000)]
        factors.text = 'var bj920505qfq={"data":[{"d":"2025-01-01","f":"1"},{"d":"1900-01-01","f":"2"}]}'
        with patch("stock_screen.requests.get", side_effect=[prices, factors]):
            result = download("920505", date(2026,12,25), date(2023,12,25), False)
        self.assertEqual(result["adjusted"][0][2], 10)
        self.assertEqual(result["adjusted"][-1][2], 11)
        self.assertEqual(result["volume"]["2026-12-25"], 600)

    def test_one_year_percentile_limit(self):
        for percentile, picked in [(79.99, True), (80, False), (97.12, False), (100, False)]:
            row = dict(code="601288", date="2026-12-25", patterns=["金叉起步"],
                       rank=1, flow=1, percentile=percentile)
            apply_selection(row, row["date"])
            self.assertEqual(row["percentile_excluded"], not picked)
            self.assertEqual(len(selected_rows([row], [row])), int(picked))

    def test_percentile_uses_three_years(self):
        # Within 3 years (~750 business days) affects percentile; older than 3 years is ignored.
        recent = [110]*150 + [90]*149 + [100]
        self.assertGreater(screen([50]*400+recent)["percentile"],
                           screen([200]*400+recent)["percentile"])
        self.assertEqual(screen([50]*100 + [110]*800 + [100])["percentile"],
                         screen([200]*100 + [110]*800 + [100])["percentile"])

    def test_first_bottom_candle_volume_and_no_late_alert(self):
        history = [14]*60 + [13.9]*10 + [12.8, 12.4, 11.7, 11.46, 11.24]
        for volume, expected in [(129, False), (130, True)]:
            closes = history + [12.27]
            row = screen(closes, [100]*5+[volume], opens=history+[11.27])
            apply_selection(row, row["date"])
            self.assertEqual(row["bottom_alert"], expected)
            self.assertEqual("横盘挖坑首阳" in row["patterns"], expected)
            later = screen(closes+[12.35], [100]*5+[volume, 250], opens=history+[11.27, 11.7])
            apply_selection(later, later["date"])
            self.assertFalse(later["bottom_alert"])
        for prior in ([14]*75, [10]*30+[14]*30+history[-15:], history[1:]):
            row = screen(prior+[12.27], [100]*5+[140], opens=prior+[11.27])
            self.assertNotIn("横盘挖坑首阳", row["patterns"])
        row = screen(history+[12.27], opens=history+[11.27])
        self.assertNotIn("横盘挖坑首阳", row["patterns"])

    def test_three_month_high_suppresses_alert(self):
        for gain, price, excluded in [(50, 27.3, True), (49.9, 28.55, False), (70, 27, False)]:
            row = dict(patterns=["横盘挖坑首阳"], gain60=gain, high60=30.33,
                       price=price, date="2026-12-25")
            apply_selection(row, row["date"])
            self.assertEqual(row["extended_excluded"], excluded)
            self.assertEqual(row["bottom_alert"], not excluded)
            apply_selection(row, "2026-12-28")
            self.assertFalse(row["bottom_alert"])

    def test_double_top_before_neckline_break(self):
        row = screen([33]*10 + [40, 37, 34, 30.18, 35, 37, 39.36, 37.93])
        row.update(code="300829", patterns=["金叉起步"], rank=1, flow=1)
        apply_selection(row, row["date"])
        self.assertEqual(row["double_top"]["valley"], 30.18)
        self.assertEqual(row["double_top"]["second"], 39.36)
        self.assertTrue(row["double_top_excluded"])
        self.assertFalse(row["special_high_excluded"])
        self.assertEqual(selected_rows([row], [row]), [])

    def test_double_top_boundaries(self):
        def detect(distance=5, age=1, second=97, trough=85, last=94):
            prices = [90]*10 + [100] + [95]*(distance-1) + [second] + [last]*age
            prices[12] = trough
            return recent_double_top([[i, p, p, p, p] for i, p in enumerate(prices)])
        self.assertIsNotNone(detect())
        self.assertIsNotNone(detect(distance=40, age=5))
        self.assertIsNotNone(detect(second=102))
        for args in [dict(distance=4), dict(distance=41), dict(age=0), dict(age=6),
                     dict(second=96.99), dict(trough=93), dict(last=96), dict(last=104)]:
            with self.subTest(args=args):
                self.assertIsNone(detect(**args))

    def test_special_high_groups_consecutive_sessions(self):
        row = screen([26]*12 + [31.24, 31.31, 28.90, 30.98, 29.92, 28.82, 28.37, 30.74])
        row.update(patterns=["金叉起步"], code="300579", rank=1, flow=1)
        apply_selection(row, row["date"])
        self.assertEqual(row["special_high"], dict(kind="重复数字", peak=31.31,
                                                  highs=[31.31, 30.98, 30.74]))
        self.assertTrue(row["special_high_excluded"])
        self.assertEqual(selected_rows([row], [row]), [])

    def test_special_high_needs_both_price_and_three_visits(self):
        for peak, other, match in [(500, 490, True), (500, 489.99, False),
                                   (31.13, 30.80, True), (31.14, 30.80, False)]:
            with self.subTest(peak=peak, other=other):
                low = peak * .90
                row = screen([low]*15 + [peak, low, other, low, other])
                row["patterns"] = ["金叉起步"]
                apply_selection(row, row["date"])
                self.assertEqual(row["special_high_excluded"], match)
                self.assertEqual(row["pick"], not match)
        self.assertIsNone(screen([28]*15 + [31.31, 31, 30.98, 28, 31])["special_high"])
        self.assertIsNone(screen([28]*14 + [31.31, 28, 31, 28, 31])["special_high"])

    def test_overhead_zone_and_excess_volume(self):
        # Historical range at 8.30–9.20, followed by a drop and a gradual rebound (<15% in 3d).
        prices = [12]*60 + [8.30, 9.20]*20 + [7.04]*11 + [6.84]*6 + [7.40, 7.60, 7.80, 8.21]
        for last_volume in (299, 300):
            row = screen(prices, [100]*120+[last_volume])
            row.update(code="300340", patterns=["涨停板突破"], rank=1, flow=1)
            apply_selection(row, row["date"])
            self.assertFalse(row["volume_excluded"])
            self.assertEqual(row["overhead_excluded"], last_volume == 300)
            self.assertEqual(len(selected_rows([row], [row])), int(last_volume < 300))
            if last_volume == 300:
                self.assertEqual(row["overhead_zone"],
                                 dict(lower=8.30, upper=9.20, sessions=40, share=40))

    def test_overhead_requires_congestion_dip_and_retest(self):
        history = [12]*60 + [8.30, 9.20]*20
        for prior, recent, price in [(history, 6.84, 8.0), (history, 6.84, 9.21),
                                     (history, 8.0, 8.21), (history[:-1], 6.84, 8.21),
                                     ([12]*75+[8.30]*25, 6.84, 8.21)]:
            row = screen(prior+[recent]*20+[price], [100]*(len(prior)+20)+[400])
            self.assertIsNone(row["overhead_zone"])
        row = screen(history+[6.84]*20+[8.21], [100]*119+[400])
        self.assertIsNone(row["overhead_zone"])

    def test_monthly_limit_boundary_and_short_history(self):
        gradual = lambda target: [100 + (target - 100) * i / 20 for i in range(21)]
        for closes, excluded in [(gradual(120), True), (gradual(119.99), False),
                                 ([100 + i * 0.5 for i in range(20)], False)]:
            row = screen(closes)
            row["patterns"] = ["金叉起步"]
            apply_selection(row, row["date"])
            self.assertEqual(row["month_excluded"], excluded)
            self.assertEqual(row["pick"], not excluded)

    def test_three_day_surge_exclusion(self):
        # Modeled on 002645 华宏科技: +23% in 3 days while 20-day gain < 20% -> must be excluded
        for ret3, excluded in [(20.0, True), (23.06, True), (19.99, False)]:
            row = dict(date="2026-12-28", patterns=["上升三角形"], gain20=16.0, ret3=ret3)
            apply_selection(row, row["date"])
            self.assertEqual(row["surge3_excluded"], excluded)
            self.assertEqual(row["pick"], not excluded)

    def test_monthly_limit_despite_last_day_decline(self):
        row = screen([34.49] + [40]*18 + [51.00, 47.53])
        row.update(patterns=["金叉起步"], rank=1, code="301368", flow=1)
        apply_selection(row, row["date"])
        self.assertAlmostEqual(row["gain20"], 37.81, places=2)
        self.assertTrue(row["month_excluded"])
        self.assertFalse(row["pick"])
        self.assertEqual(selected_rows([], [row]), [])

    def test_upper_shadow_after_runup(self):
        days = pd.bdate_range(end="2026-12-25", periods=22).strftime("%Y-%m-%d")
        bars = [[day, price, price, price, price] for day, price in
                zip(days, [8.59] + [10 + i*.25 for i in range(19)] + [15.09])]
        for opening, close in [(15.10, 15.78), (15.78, 15.10)]:
            row = signals(bars + [[days[-1], opening, close, 17.20, 14.86]], {}, "300369")
            row.update(patterns=["金叉起步"], rank=1, code="300369", flow=1)
            self.assertAlmostEqual(row["prior_gain20"], 75.67, places=2)
            apply_selection(row, days[-1])
            self.assertTrue(row["shadow_excluded"])
            self.assertEqual(selected_rows([row], [row]), [])
            self.assertEqual(row["patterns"], ["金叉起步"])

    def test_upper_shadow_boundaries(self):
        item = dict(date="2026-12-25", patterns=["金叉起步"], prior_gain20=30,
                    high20=104, high=104, low=96, opening=98, price=100)
        for changes in ({}, dict(prior_gain20=29.99), dict(high20=108), dict(low=95.99),
                        dict(opening=97.99), dict(opening=100, high=101, low=99)):
            with self.subTest(changes=changes):
                row = dict(item, **changes)
                apply_selection(row, row["date"])
                self.assertEqual(row["shadow_excluded"], not changes)
                self.assertEqual(row["pick"], bool(changes))

    def test_heavy_volume_upper_shadow(self):
        # Modeled on 603906 on 2026-12-28: O=15.52, C=15.94, H=16.40, L=15.51, vol_ratio=3.69
        base = dict(date="2026-12-28", patterns=["阳包阴"], opening=15.52, price=15.94,
                    high=16.40, low=15.51, volume_ratio=3.69)
        row = dict(base)
        apply_selection(row, row["date"])
        self.assertTrue(row["vol_shadow_excluded"])
        self.assertFalse(row["pick"])

        # Boundary checks: volume < 3x, shadow < body, shadow < 2.5% of top, shadow < 45% of range
        for changes in (dict(volume_ratio=2.99), dict(opening=15.30), dict(high=16.25), dict(low=15.20)):
            with self.subTest(changes=changes):
                r = dict(base, **changes)
                apply_selection(r, r["date"])
                self.assertFalse(r["vol_shadow_excluded"])
                self.assertTrue(r["pick"])

        # Low-position exemption: percentile <= 35%, gain20 <= 10%, gain60 <= 15% -> NOT excluded
        low_row = dict(base, percentile=10.0, gain20=-5.0, gain60=-20.0)
        apply_selection(low_row, low_row["date"])
        self.assertFalse(low_row["vol_shadow_excluded"])
        self.assertTrue(low_row["pick"])

    def test_backtest_archive_immutable_and_15_day_limit(self):
        import selection_backtest as sb
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with patch.object(sb, "ARCHIVE_ROOT", tmp_path):
                # 0. Tushare因子 (stocks) is archived normally; 我的因子 (duckhead) only archives score >= 70
                sb.archive_selection("stocks", {
                    "day": "2026-12-20",
                    "selected": [{"code": "600001", "name": "甲", "price": 10.0, "patterns": ["阳包阴"]}],
                })
                saved_s = sb._load_json(tmp_path / "stocks" / "2026-12-20.json", {})
                self.assertEqual([i["code"] for i in saved_s["items"]], ["600001"])

                # 1. Past trading day is frozen once archived (only score >= 70 enters, cannot drop/alter)
                sb.archive_selection("duckhead", {
                    "day": "2026-12-20",
                    "rows": [{"code": "600001", "name": "甲", "price": 10.0, "score": 78.0, "patterns": ["阳包阴"]},
                             {"code": "600002", "name": "乙", "price": 20.0, "score": 72.0, "patterns": ["老鸭头"]},
                             {"code": "600009", "name": "低分", "price": 15.0, "score": 65.0, "patterns": ["老鸭头"]}],
                })
                sb.archive_selection("duckhead", {
                    "day": "2026-12-20",
                    "rows": [{"code": "600001", "name": "甲", "price": 10.0, "score": 78.0, "patterns": ["阳包阴"]}],
                })
                saved = sb._load_json(tmp_path / "duckhead" / "2026-12-20.json", {})
                self.assertEqual([i["code"] for i in saved["items"]], ["600001", "600002"])

                # 2. Same day is append-only (dropped stock remains, newly added >= 70 stock is appended)
                today = datetime.now(CHINA_TIME).date().isoformat()
                sb.archive_selection("duckhead", {
                    "day": today,
                    "rows": [{"code": "600001", "name": "甲", "price": 10.0, "score": 80.0, "patterns": ["阳包阴"]},
                             {"code": "600002", "name": "乙", "price": 20.0, "score": 75.0, "patterns": ["老鸭头"]}],
                })
                sb.archive_selection("duckhead", {
                    "day": today,
                    "rows": [{"code": "600003", "name": "丙", "price": 30.0, "score": 71.0, "patterns": ["W底"]},
                             {"code": "600004", "name": "丁", "price": 12.0, "score": 69.5, "patterns": ["W底"]}],
                })
                saved_today = sb._load_json(tmp_path / "duckhead" / f"{today}.json", {})
                self.assertEqual([i["code"] for i in saved_today["items"]], ["600001", "600002", "600003"])

    def test_high_gain_macd_warning(self):
        # A large advance followed by contracting bars with one small rebound.
        closes = [15.18]*60 + [15.72, 15.19, 14.90, 14.91, 15.85, 17.44, 19.18,
                                19.92, 19.81, 21.79, 23.04, 23.40, 23.36, 23.60,
                                22.87, 24.49, 24.06, 23.43, 25.77, 25.35]
        row = screen(closes)
        self.assertNotIn("均线多头排列", row["patterns"])
        row["patterns"] = ["金叉起步"]
        self.assertAlmostEqual(row["gain20"], 67.0, places=1)
        self.assertGreater(row["macd_contraction"], 50)
        apply_selection(row, row["date"])
        self.assertTrue(row["macd_excluded"])
        self.assertFalse(row["pick"])
        row["gain60"] = 0  # Isolate the 20-session MACD thresholds.
        row["percentile"] = 50
        for gain, shrink, warning in [(30, 50, True), (29.99, 60, False), (60, 49.99, False)]:
            row.update(gain20=gain, macd_contraction=shrink)
            apply_selection(row, row["date"])
            self.assertEqual(row["macd_excluded"], warning)
            self.assertEqual(row["pick"], not (warning or row["month_excluded"]))

    def test_macd_warning_uses_only_current_positive_run(self):
        self.assertIsNone(macd_contraction(pd.Series([10.]*34)))
        for gaps, expected in [([20, -1, 5, 4, 3.5, 3.75, 3], 40),
                               ([10, 8, 6, 2, 3], None),
                               ([10, 6, 7, 8, 3], None),
                               ([10, 8, 6, 4, -1], None),
                               ([10, -1, 6, 4, 2], None)]:
            gap = pd.Series([0.]*(40-len(gaps)) + gaps)
            dea = pd.Series([1.]*40)
            with patch("stock_screen.macd_lines", return_value=(dea+gap, dea)):
                self.assertEqual(macd_contraction(dea), expected)

    def test_turnover_spike_after_runup(self):
        for previous, today, rate, excluded in [(110, 105, 4, True), (110, 115, 3.99, False),
                                                (109.99, 120, 5, False), (110, 112, None, False)]:
            with self.subTest(previous=previous, rate=rate):
                row = screen([100, 102, 104, 106, 108, previous, today])
                row.update(code="600123", flow=4, rank=1, patterns=["红三兵"])
                days = pd.bdate_range(end=row["date"], periods=6).strftime("%Y-%m-%d")
                rates = dict(zip(days, [1, 2, 3, 2, 2, rate]))
                with patch("stock_screen.turnover_history", return_value=rates) as get_rates:
                    check_turnover(row, [[day] for day in days], row["code"])
                    self.assertEqual(get_rates.called, previous >= 110)
                apply_selection(row, row["date"])
                self.assertFalse(row["volume_excluded"])
                self.assertEqual(row["turnover_excluded"], excluded)
                self.assertEqual(len(selected_rows([row], [row])), int(not excluded))

    def test_both_exclusions_apply(self):
        row = screen([100]*9 + [115, 120], [100]*5+[300])
        row.update(patterns=["红三兵"], turnover_ratio=2)
        apply_selection(row, row["date"])
        self.assertTrue(row["volume_excluded"] and row["turnover_excluded"])
        self.assertFalse(row["pick"])

    def test_exclude_only_when_both_thresholds_met(self):
        for close, volume, excluded in [(120, 300, True), (120, 299, False),
                                        (119.99, 300, False), (125, 500, True)]:
            with self.subTest(close=close, volume=volume):
                row = screen([130]*10+[100]+[112]*9+[close], [80, 120, 100, 100, 100, volume])
                row.update(code="600123", flow=4, rank=1, patterns=["红三兵"])
                apply_selection(row, row["date"])
                self.assertEqual(row["volume_ratio"], volume/100)
                self.assertEqual(row["excluded"], excluded)
                self.assertEqual(row["pick"], not excluded)
                self.assertEqual(row["patterns"], ["红三兵"])
                self.assertEqual(len(selected_rows([row], [row])), int(not excluded))

    def test_exclusion_requires_complete_data(self):
        for row in (screen([100]+[112]*9+[125], [100]*4+[400]),
                    screen([100]+[112]*9+[125], [100, 0, 100, 100, 100, 400]),
                    screen([100]+[112]*8+[125], [100]*5+[400])):
            row["patterns"] = ["红三兵"]
            apply_selection(row, row["date"])
            self.assertTrue(row["pick"])
            apply_selection(row, "2026-12-28")
            self.assertFalse(row["pick"])

    def test_single_day_threshold(self):
        for close, hot in [(105, False), (105.01, True)]:
            row = screen([100, close] + [100] * 9)
            self.assertEqual(row["hot"], hot)
        self.assertFalse(screen([100, 104] + [108] * 9)["hot"])
        self.assertFalse(screen([100] + [106] * 11)["hot"])

    def test_double_volume_and_hot_not_excluded(self):
        closes = [100] * 20 + [110]
        row = screen(closes, [100]*5+[200])
        self.assertTrue(row["hot"])
        self.assertIn("倍量突破平台", row["patterns"])
        self.assertIn("涨停板突破", row["patterns"])
        self.assertNotIn("倍量突破平台", screen(closes,[100]*5+[199])["patterns"])
        self.assertNotIn("倍量突破平台", screen(closes)["patterns"])

    def test_weekly_confirmation(self):
        idx = pd.date_range(end="2026-12-25", periods=61, freq="W-FRI")
        s = pd.Series([100.]*59 + [95., 101.], index=idx)
        self.assertTrue(weekly_cross(s))
        self.assertIsNone(weekly_cross(s.iloc[:-1]))
        s.index = idx[:-1].append(pd.DatetimeIndex(["2026-12-24"]))
        self.assertIsNone(weekly_cross(s))

    def test_price_patterns(self):
        self.assertIn("红三兵", screen([101, 103, 106], opens=[100,101,103])["patterns"])
        self.assertIn("阳包阴", screen([99,98,102], opens=[99,100,97])["patterns"])
        self.assertNotIn("红三兵", screen([101,102,103], opens=[100,101,102])["patterns"])
        self.assertFalse(screen([100]*70,[100]*5+[40]*3)["patterns"])
        self.assertNotIn("均线多头排列", screen(list(range(100,170)))["patterns"])
        self.assertNotIn("均线多头排列", screen([100*1.01**i for i in range(70)])["patterns"])

    def test_unique_union(self):
        item = dict(code="000001", patterns=["金叉起步"], rank=1, flow=9, pick=True)
        two = [dict(item, flow=11),dict(item, code="000002"),dict(item, code="000003",pick=False)]
        selected = selected_rows([item], two)
        self.assertEqual(len(selected),2)
        self.assertEqual(selected[0]["periods"],[1,2])
        self.assertEqual(selected[0]["flow2"],11)
        self.assertEqual(selected[1]["periods"],[2])
        self.assertNotIn("flow1",selected[1])

    def test_two_day_uses_whole_market(self):
        day=date(2026,12,25)
        today = {str(i):dict(stockNo=str(i),mainMoney=1000-i) for i in range(550)}
        yesterday = {"549":dict(stockNo="549",mainMoney=700)}
        with TemporaryDirectory() as tmp, patch.object(flow_history,"ROOT",Path(tmp)):
            flow_history.save(Path(tmp)/str(day)/"previous.json","2026-12-24")
            flow_history.save(Path(tmp)/str(day)/"market-1.json",today)
            flow_history.save(Path(tmp)/"2026-12-24"/"market-1.json",yesterday)
            rows = flow_history.two_day(day,list(today.values())[:500])
        self.assertEqual(len(rows),500)
        self.assertEqual(rows[0],dict(stockNo="549",mainMoney=1151))

    def test_three_day_and_retained_pool_selection(self):
        one = [dict(code="000001", name="一号", patterns=["金叉起步"], rank=2, flow=5, pick=True, price=10.5, date="2026-12-25")]
        two = [dict(code="000001", name="一号", patterns=["金叉起步"], rank=4, flow=8, pick=True, price=10.5, date="2026-12-25")]
        three = [dict(code="000003", name="三号", patterns=["红三兵"], rank=1, flow=12, pick=True, price=20.0, date="2026-12-25")]
        retained = [
            dict(code="000004", name="留池有效", patterns=["阳包阴"], rank=301, flow=None, pick=True, price=15.0, date="2026-12-25"),
            dict(code="000005", name="留池观察中", patterns=[], rank=301, flow=None, pick=False, price=9.7, date="2026-12-25"),
            dict(code="000006", name="留池止损淘汰", patterns=[], rank=301, flow=None, pick=False, price=9.0, date="2026-12-25"),
        ]
        pool = {
            "000001": dict(code="000001", name="一号", entry_day="2026-12-23", entry_price=10.0, entry_patterns=["金叉起步"]),
            "000004": dict(code="000004", name="留池有效", entry_day="2026-12-22", entry_price=14.8, entry_patterns=["阳包阴"]),
            "000005": dict(code="000005", name="留池观察中", entry_day="2026-12-22", entry_price=10.0, entry_patterns=["N字前两笔"]),
            "000006": dict(code="000006", name="留池止损淘汰", entry_day="2026-12-22", entry_price=10.0, entry_patterns=["N字前两笔"]),
        }
        selected = selected_rows(one, two, three, retained, pool=pool, day="2026-12-25")
        by_code = {r["code"]: r for r in selected}
        self.assertEqual(set(by_code), {"000001", "000003", "000004", "000005"})
        self.assertEqual(by_code["000001"]["periods"], [1, 2])
        self.assertEqual(by_code["000001"]["entry_day"], "2026-12-23")
        self.assertFalse(by_code["000001"]["retained"])
        self.assertEqual(by_code["000003"]["periods"], [3])
        self.assertEqual(by_code["000003"]["flow3"], 12)
        self.assertEqual(by_code["000003"]["entry_day"], "2026-12-25")
        self.assertEqual(by_code["000004"]["periods"], [])
        self.assertTrue(by_code["000004"]["retained"])
        self.assertFalse(by_code["000004"]["watch_only"])
        self.assertEqual(by_code["000004"]["entry_day"], "2026-12-22")
        self.assertTrue(by_code["000005"]["retained"])
        self.assertTrue(by_code["000005"]["watch_only"])
        self.assertEqual(by_code["000005"]["watch_limit"], 3)
        self.assertNotIn("000006", by_code)

    def test_n_first_two_legs_and_watch_retention(self):
        import numpy as np
        import pandas as pd
        import stock_patterns as sp

        n = 25
        o = np.full(n, 10.0)
        c = np.full(n, 10.0)
        h = np.full(n, 10.1)
        l = np.full(n, 9.9)
        v = np.full(n, 1000.0)
        # Surge day (-4): +8% big yang, 2.6x volume
        o[-4], c[-4], h[-4], l[-4], v[-4] = 10.0, 10.8, 10.9, 9.95, 2600.0
        # 3-day shrinking pullback holding above surge midpoint (10.4), ending with hammer
        o[-3], c[-3], h[-3], l[-3], v[-3] = 10.75, 10.60, 10.80, 10.50, 1600.0
        o[-2], c[-2], h[-2], l[-2], v[-2] = 10.55, 10.45, 10.60, 10.40, 1200.0
        o[-1], c[-1], h[-1], l[-1], v[-1] = 10.42, 10.43, 10.46, 10.15, 900.0
        m20 = pd.Series(c).rolling(20).mean().to_numpy()
        hit, confirm = sp.n_first_two_legs(o, c, h, l, v, m20, "000001")
        self.assertTrue(hit)
        self.assertTrue(confirm)

        bars = [[f"2026-12-{i:02d}", 10.0, 10.0, 10.0, 10.0] for i in range(1, 22)]
        # Within 3-day window & mild -4% pullback -> retain
        keep, days, lim, gain = sp.should_retain_watch(
            {"price": 9.6, "excluded": False, "pick": False},
            {"entry_day": "2026-12-18", "entry_price": 10.0, "entry_patterns": [sp.N_TWO_LEGS]},
            bars,
        )
        self.assertTrue(keep)
        self.assertEqual(days, 3)
        self.assertEqual(lim, 3)
        # Drop > 8% -> stop-loss exit
        keep2, *_ = sp.should_retain_watch(
            {"price": 9.1, "excluded": False, "pick": False},
            {"entry_day": "2026-12-18", "entry_price": 10.0, "entry_patterns": [sp.N_TWO_LEGS]},
            bars,
        )
        self.assertFalse(keep2)
        # Beyond 3 trading days without fresh pattern/volume-price pick -> exit
        keep3, _, lim3, _ = sp.should_retain_watch(
            {"price": 9.8, "excluded": False, "pick": False},
            {"entry_day": "2026-12-17", "entry_price": 10.0, "entry_patterns": ["阳包阴"]},
            bars,
        )
        self.assertFalse(keep3)
        self.assertEqual(lim3, 3)
        # +21% rally without new pattern -> take-profit exit
        keep4, *_ = sp.should_retain_watch(
            {"price": 12.1, "excluded": False, "pick": False},
            {"entry_day": "2026-12-18", "entry_price": 10.0, "entry_patterns": [sp.N_TWO_LEGS]},
            bars,
        )
        self.assertFalse(keep4)

    def test_pool_persistence_and_migration(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pool_file = tmp_path / "pool.json"
            report_file = tmp_path / "screen.json"
            with patch.object(stock_screen, "POOL", pool_file), patch.object(stock_screen, "REPORT", report_file):
                stock_screen.save(report_file, dict(
                    day="2026-12-24",
                    selected=[dict(code="600001", name="旧入选")],
                ))
                migrated = stock_screen.load_pool()
                self.assertEqual(migrated["600001"]["entry_day"], "2026-12-24")
                stock_screen.save_pool([dict(code="600001", name="旧入选", entry_day="2026-12-24"),
                                        dict(code="600002", name="新入选")], "2026-12-25")
                loaded = stock_screen.load_pool()
                self.assertEqual(loaded["600001"]["entry_day"], "2026-12-24")
                self.assertEqual(loaded["600002"]["entry_day"], "2026-12-25")

    def test_risk_exclusion_blocks_pick_and_alerts(self):
        row = dict(code="002681", name="奋达科技", date="2026-12-25",
                   patterns=["横盘挖坑首阳"],
                   risks=[dict(kind="大规模减持", detail="减持计划 3%（2026-11-05 至 2027-02-04）")])
        apply_selection(row, "2026-12-25")
        self.assertTrue(row["risk_excluded"])
        self.assertTrue(row["excluded"])
        self.assertFalse(row["pick"])
        self.assertFalse(row["bottom_alert"])

    def test_reduction_plan_parsing_and_filtering(self):
        today = date(2026, 12, 27)
        # Active large reduction with explicit date range
        plan = dict(day="2026-10-15", title="关于控股股东减持股份的预披露公告", id="AN1")
        text_active = "计划自本公告披露之日起15个交易日后的3个月内（即2026年11月5日起至2027年2月4日止）,合计减持不超过总股本的3.00%。"
        risks = stock_risks.evaluate_stock("002681", "奋达科技", [plan], today, fetch_content=lambda c, n: text_active)
        self.assertEqual(len(risks), 1)
        self.assertEqual(risks[0]["kind"], "大规模减持")
        self.assertEqual(risks[0]["pct"], 3.0)

        # Upcoming large reduction starting within 30 days
        text_upcoming = "减持期间2027年1月15日～2027年4月14日，计划减持比例不超过：2%。"
        risks = stock_risks.evaluate_stock("600001", "示例", [plan], today, fetch_content=lambda c, n: text_upcoming)
        self.assertEqual(len(risks), 1)

        # Reduction starting more than 30 days away -> not excluded yet
        text_far = "减持期间2027年2月10日～2027年5月9日，计划减持比例不超过：2%。"
        self.assertEqual(stock_risks.evaluate_stock("600001", "示例", [plan], today, fetch_content=lambda c, n: text_far), [])

        # Reduction ended within past 30 days -> still excluded (+/-30d rule)
        plan_sep = dict(day="2026-09-01", title="关于控股股东减持股份的预披露公告", id="AN1b")
        text_recent_end = "减持期间2026年9月24日～2026年12月22日，计划减持比例不超过：1%。"
        self.assertEqual(len(stock_risks.evaluate_stock("603200", "上海洗霸", [plan_sep], today, fetch_content=lambda c, n: text_recent_end)), 1)

        # Reduction ended more than 30 days ago -> not excluded
        plan_aug = dict(day="2026-08-01", title="关于控股股东减持股份的预披露公告", id="AN1c")
        text_expired = "减持期间2026年8月20日～2026年11月20日，计划减持比例不超过：1%。"
        self.assertEqual(stock_risks.evaluate_stock("603200", "上海洗霸", [plan_aug], today, fetch_content=lambda c, n: text_expired), [])

        # Reduction >= 0.5% active within +/-30d -> excluded; tiny reduction (< 0.5%) -> ignored
        text_small = ("计划减持比例不超过：0.50%，减持期间2026年11月5日至2027年2月4日。"
                      "采取集中竞价交易方式减持的，在任意连续90个自然日内，减持股份的总数不超过公司总股本的1%。")
        self.assertEqual(len(stock_risks.evaluate_stock("600002", "小额减持", [plan], today, fetch_content=lambda c, n: text_small)), 1)
        text_tiny = "计划减持比例不超过：0.20%，减持期间2026年11月5日至2027年2月4日。"
        self.assertEqual(stock_risks.evaluate_stock("600002", "零星减持", [plan], today, fetch_content=lambda c, n: text_tiny), [])

        # Relative window (BJ format)
        bj_plan = dict(day="2026-10-30", title="持股5%以上股东拟减持股份的预披露公告", id="AN2")
        text_bj = "不超过3,291,765股1.50%集中竞价或大宗交易自本公告披露之日起3个交易日后的3个月内"
        risks = stock_risks.evaluate_stock("920522", "纳科诺尔", [bj_plan], today, fetch_content=lambda c, n: text_bj)
        self.assertEqual(len(risks), 1)
        self.assertEqual(risks[0]["pct"], 1.5)

        # Completed or terminated plan -> not excluded
        done = dict(day="2026-11-30", title="股东提前终止减持计划公告", id="AN3")
        self.assertEqual(stock_risks.evaluate_stock("920599", "同力股份", [bj_plan, done], today,
                                                    fetch_content=lambda c, n: text_bj), [])

        # Voluntary non-reduction commitment -> not excluded
        no_red = dict(day="2026-11-28", title="关于控股股东自愿承诺不减持公司股份的公告", id="AN4")
        self.assertEqual(stock_risks.evaluate_stock("688720", "艾森股份", [no_red], today,
                                                    fetch_content=lambda c, n: text_active), [])

    def test_investigation_penalty_and_st_risks(self):
        today = date(2026, 12, 27)
        inv = dict(day="2026-11-04", title="关于收到中国证券监督管理委员会立案告知书的公告", id="AN10")
        risks = stock_risks.evaluate_stock("603578", "三星新材", [inv], today)
        self.assertEqual([r["kind"] for r in risks], ["立案调查"])

        # Concluded investigation -> not excluded
        closed = dict(day="2026-12-01", title="关于中国证监会立案调查终结的公告", id="AN11")
        self.assertEqual(stock_risks.evaluate_stock("603578", "三星新材", [inv, closed], today), [])

        # ST stock -> excluded even without notices
        st_risks = stock_risks.evaluate_stock("000001", "*ST示例", [], today)
        self.assertEqual([r["kind"] for r in st_risks], ["风险警示"])
        st_row = dict(code="688201", name="ST信安", date="2026-12-25", patterns=["阳包阴"])
        apply_selection(st_row, "2026-12-25")
        self.assertTrue(st_row["st_excluded"] and st_row["risk_excluded"] and not st_row["pick"])
        self.assertTrue(duckhead_screen.is_st("ST信安"))
        self.assertTrue(duckhead_screen.is_st("*st某某"))
        self.assertFalse(duckhead_screen.is_st("平安银行"))

    def test_expanded_major_negative_risks(self):
        today = date(2026, 12, 29)
        # Regulatory warning, major contract termination, judicial freeze
        notices = [
            dict(day="2026-10-30", title="关于对公司及有关责任人予以监管警示的决定", id="AN30"),
            dict(day="2026-12-21", title="关于与合作方签署《终止协议》的公告", id="AN31"),
            dict(day="2026-10-10", title="关于股东部分股份被司法冻结的公告", id="AN32"),
        ]
        risks = stock_risks.evaluate_stock("300122", "示例股", notices, today)
        kinds = {r["kind"] for r in risks}
        self.assertTrue({"监管警示", "重大终止", "司法冻结"}.issubset(kinds))

        # Non-negative terminations (buyback / incentive / reduction termination) must NOT trigger
        benign = [
            dict(day="2026-12-20", title="关于提前终止减持计划的公告", id="AN33"),
            dict(day="2026-12-20", title="关于解除股东部分股份司法冻结的公告", id="AN34"),
        ]
        self.assertEqual(stock_risks.evaluate_stock("300122", "示例股", benign, today), [])

        # Earnings risk rules: cumulative loss, single-quarter loss, steep YoY drop
        self.assertEqual(stock_risks.evaluate_earnings(dict(period="2026三季报", net=-0.91, yoy=-107.0))["kind"], "业绩亏损")
        self.assertEqual(stock_risks.evaluate_earnings(dict(period="2026三季报", net=1.37, yoy=-20.0, q_net=-0.42, q_yoy=-174.0))["kind"], "业绩转亏")
        self.assertEqual(stock_risks.evaluate_earnings(dict(period="2026三季报", net=12.88, yoy=-39.5))["kind"], "业绩大降")
        self.assertEqual(stock_risks.evaluate_earnings(dict(period="2026三季报", net=2.0, yoy=-15.0, q_net=0.5, q_yoy=-47.5))["kind"], "单季业绩大降")
        self.assertIsNone(stock_risks.evaluate_earnings(dict(period="2026三季报", net=5.0, yoy=12.0, q_net=1.8, q_yoy=8.0)))
        # Forgive losses/drops caused by FX exchange loss or fair-value change loss (adjusted profit/YoY healthy)
        self.assertIsNone(stock_risks.evaluate_earnings(dict(
            period="2026三季报", net=6.13, yoy=-56.37, q_net=0.11, q_yoy=-98.08,
            adj_net=12.53, adj_yoy=-19.77, adj_q_net=4.4, adj_q_yoy=-32.6,
            fx_loss=7.53, q_fv_loss=3.1,
        )))
        # Still reject if core earnings remain negative even after adding back fair-value loss
        self.assertEqual(stock_risks.evaluate_earnings(dict(
            period="2026三季报", net=18.56, yoy=17.8, q_net=-8.46, q_yoy=-153.65,
            adj_net=18.79, adj_yoy=16.69, adj_q_net=-1.68, adj_q_yoy=-110.59,
            q_fv_loss=7.97,
        ))["kind"], "业绩转亏")

    def test_low_position_shrinking_volume_harami(self):
        # 25 sessions: mostly around 14-15 (high), then down to ~13 with shrinking bearish inside bar
        days = pd.bdate_range(end="2026-12-24", periods=25).strftime("%Y-%m-%d")
        bars = [[d, 14.5, 14.5, 14.6, 14.4] for d in days[:-2]]
        bars.append([days[-2], 13.40, 12.99, 13.55, 12.90])  # first bearish candle (-3.06%)
        bars.append([days[-1], 13.18, 13.03, 13.30, 12.92])  # second bearish inside bar, no new low
        vols = dict(zip(days[-6:], [110, 100, 185, 131, 86, 71]))
        row = signals(bars, vols, "603138")
        self.assertIn("低位缩量孕线", row["patterns"])

        # Breaks prior low -> must NOT match
        broken = bars[:-1] + [[days[-1], 13.18, 13.03, 13.30, 12.89]]
        self.assertNotIn("低位缩量孕线", signals(broken, vols, "603138")["patterns"])

        # Not shrinking volume (higher than prev day) -> must NOT match
        high_vol = dict(zip(days[-6:], [110, 100, 185, 131, 86, 90]))
        self.assertNotIn("低位缩量孕线", signals(bars, high_vol, "603138")["patterns"])

        # High position (above 50% 1y percentile) -> must NOT match
        high_bars = [[d, 10.0, 10.0, 10.1, 9.9] for d in days[:-2]] + bars[-2:]
        self.assertNotIn("低位缩量孕线", signals(high_bars, vols, "603138")["patterns"])

    def test_recent_large_unlock_exclusion(self):
        today = date(2026, 12, 27)
        # Within 30 days of unlock listing date and notice date (e.g. 688781 3.22% unlock)
        notice = dict(day="2026-12-18", title="关于首次公开发行网下配售限售股上市流通公告", id="AN20")
        text_unlock = "本次解除限售股份数量为32,222,855股,占公司总股本的3.22%,本次解除限售股份的上市流通日期为2026年12月25日。"
        risks = stock_risks.evaluate_stock("688781", "视涯科技-UW", [notice], today, fetch_content=lambda c, n: text_unlock)
        self.assertEqual(len(risks), 1)
        self.assertEqual(risks[0]["kind"], "限售股解禁")
        self.assertEqual(risks[0]["pct"], 3.22)
        self.assertEqual(risks[0]["day"], "2026-12-25")

        # Notice > 30 days ago, but unlock listing date is within 30 days -> still excluded
        early_notice = dict(day="2026-11-20", title="关于首次公开发行部分限售股上市流通的公告", id="AN21")
        text_later_unlock = "本次解除限售股份的上市流通日期为2026年12月05日,占公司总股本的2.50%。"
        risks = stock_risks.evaluate_stock("688720", "艾森股份", [early_notice], today, fetch_content=lambda c, n: text_later_unlock)
        self.assertEqual(len(risks), 1)
        self.assertEqual(risks[0]["day"], "2026-12-05")

        # Upcoming unlock within 30 days in the future -> excluded
        future_notice = dict(day="2026-12-26", title="关于向特定对象发行股票的股份上市流通提示性公告", id="AN22")
        text_future = "本次限售股上市流通日期为2027年1月10日,占公司总股本的4.00%。"
        risks = stock_risks.evaluate_stock("000683", "博源化工", [future_notice], today, fetch_content=lambda c, n: text_future)
        self.assertEqual(len(risks), 1)

        # Both notice date and unlock date > 30 days ago -> not excluded
        old_notice = dict(day="2026-11-01", title="关于首次公开发行前已发行股份上市流通的提示性公告", id="AN23")
        text_old = "本次解除限售股份的上市流通日期为2026年11月05日,占公司总股本的12.50%。"
        self.assertEqual(stock_risks.evaluate_stock("301001", "示例股", [old_notice], today, fetch_content=lambda c, n: text_old), [])

        # Broker verification opinion or cancellation -> ignored
        broker = dict(day="2026-12-18", title="保荐机构关于公司限售股上市流通的核查意见", id="AN24")
        cancel = dict(day="2026-12-18", title="关于回购注销部分尚未解除限售的限制性股票的公告", id="AN25")
        self.assertEqual(stock_risks.evaluate_stock("301001", "示例股", [broker, cancel], today, fetch_content=lambda c, n: text_unlock), [])

    def test_market_cap_floor(self):
        for cap, float_cap, picked in [
            (29.99, 29.99, False), (80.0, 34.99, False), (35.0, 35.0, True),
            (45.0, 38.0, True), (120.5, 90.0, True), (4999.99, 2000.0, True),
            (5000.0, 2500.0, False), (6000.0, 5000.0, False), (None, None, True),
        ]:
            with self.subTest(cap=cap, float_cap=float_cap):
                row = dict(code="603138", date="2026-12-25", patterns=["阳包阴"],
                           rank=1, flow=1, cap=cap, float_cap=float_cap)
                apply_selection(row, row["date"])
                self.assertEqual(row["pick"], picked)
                self.assertEqual(row["float_cap_excluded"], float_cap is not None and float_cap < 35)

    def test_volume_surge_shrinking_hold(self):
        # Modeled on 603906 (2026-12-22 surge + 12-23 & 12-24 shrinking volume holding base)
        days = pd.bdate_range(end="2026-12-24", periods=16).strftime("%Y-%m-%d")
        bars = [[d, 13.5, 13.6, 13.8, 13.1] for d in days[:-3]]
        bars.append([days[-3], 13.72, 14.45, 15.09, 13.68])  # +6.25% volume surge
        bars.append([days[-2], 14.50, 13.87, 14.50, 13.75])  # shrinking vol day 1
        bars.append([days[-1], 13.90, 13.55, 13.91, 13.38])  # shrinking vol day 2, above 10d low
        vols = dict(zip(days[-9:], [230, 231, 286, 216, 139, 114, 604, 450, 284]))
        self.assertIn("放量后缩量不破低", signals(bars, vols, "603906")["patterns"])

        # Volume rebounds on day 2 -> not monotonically shrinking
        bad_vol = dict(zip(days[-9:], [230, 231, 286, 216, 139, 114, 604, 450, 460]))
        self.assertNotIn("放量后缩量不破低", signals(bars, bad_vol, "603906")["patterns"])

        # Breaks below 10-day base low -> must NOT match
        broken = bars[:-1] + [[days[-1], 13.90, 13.55, 13.91, 13.00]]
        self.assertNotIn("放量后缩量不破低", signals(broken, vols, "603906")["patterns"])

    def test_duckhead_detection_and_kline15(self):
        # 65 sessions: flat/rising base around 10, 2-day surge to 11.6 (+16%),
        # gentle shrinking-volume pullback to 10.7 (above start 10.0), then 4-day sideways flat
        days = pd.bdate_range(end="2026-12-25", periods=70).strftime("%Y-%m-%d")
        closes = ([9.8 + i * 0.004 for i in range(60)]
                  + [10.0, 10.8, 11.6]          # surge: 2 days +16%
                  + [11.3, 11.0, 10.8]          # gentle pullback
                  + [10.75, 10.82, 10.70, 10.78])  # 4-day narrow sideways base
        vols = [100.0] * 61 + [240.0, 260.0] + [140.0, 120.0, 100.0] + [90.0, 85.0, 80.0, 82.0]
        bars = [[d, c, c, c * 1.01, c * 0.99] for d, c in zip(days, closes)]
        vol_map = dict(zip(days, vols))

        hit = duckhead_screen.detect_duckhead(bars, vol_map)
        self.assertIsNotNone(hit)
        self.assertIn("老鸭头", hit["patterns"])
        self.assertEqual(len(hit["kline15"]), 15)

        # Unified evaluate_bars excludes historical high (>= 80% percentile)
        eval_hit = duckhead_screen.evaluate_bars("000001", "示例股", bars, vol_map, "2026-12-25")
        self.assertIsNone(eval_hit)  # all 60 prior bars were below 10.78 -> percentile > 80%

        # A valid low-position 老鸭头 alone no longer qualifies for entry.
        low_days = pd.bdate_range(end="2026-12-25", periods=120).strftime("%Y-%m-%d")
        low_closes = [14.0] * 50 + closes
        low_vols = dict(zip(low_days, [100.0] * 50 + vols))
        low_bars = [[d, c, c, c * 1.01, c * 0.99] for d, c in zip(low_days, low_closes)]
        low_hit = duckhead_screen.evaluate_bars("000001", "低位股", low_bars, low_vols, "2026-12-25")
        self.assertIsNone(low_hit)
        observed = duckhead_screen.evaluate_bars("000001", "低位股", low_bars, low_vols,
                                                 "2026-12-25", include_watch=True)
        self.assertEqual(observed["patterns"], ["老鸭头"])
        self.assertFalse(observed["pick"])
        self.assertLess(observed["percentile"], 80)

        # Breaks below surge start point -> must NOT match
        broken_closes = closes[:-4] + [9.5, 9.6, 9.55, 9.58]
        broken_bars = [[d, c, c, c * 1.01, c * 0.99] for d, c in zip(days, broken_closes)]
        self.assertIsNone(duckhead_screen.detect_duckhead(broken_bars, vol_map))

        # No volume contraction during pullback/flat -> must NOT match
        heavy_vols = dict(zip(days, [100.0] * 61 + [240.0, 260.0] + [240.0] * 7))
        self.assertIsNone(duckhead_screen.detect_duckhead(bars, heavy_vols))

    def test_ths_funds(self):
        import ths_flow
        html = """<span class="page_info">1/105</span><table>
        <tr><th>股票代码</th><th>股票简称</th><th>最新价</th><th>净额(元)</th></tr>
        <tr><td>000001</td><td>A</td><td>11</td><td>-2.1万</td></tr></table>"""
        self.assertEqual(ths_flow.parse_page(html,1,1)[1][0]["mainMoney"],-21000)
        three = html.replace("净额","资金流入净额").replace("-2.1万","1.2亿")
        self.assertEqual(ths_flow.parse_page(three,3,1)[1][0]["mainMoney"],120000000)
        with self.assertRaises(ValueError):
            ths_flow.parse_page(html,3,1)
        with self.assertRaises(ValueError):
            ths_flow.parse_page(html,1,2)
        with patch("ths_flow.rankings",return_value=(date(2026,12,28),[],[],{},{})), patch("eastmoney_flow.rankings") as em:
            self.assertEqual(stock_screen.flow_lists({})[-1],"同花顺")
            em.assert_not_called()

    @patch("ths_flow.rankings",side_effect=ValueError)
    def test_eastmoney_dual_rankings(self, ths):
        def page(endpoint, **params):
            if endpoint == "ulist.np/get":
                return [dict(f12="600000", f267=-1e8, f297=20261228)]
            start = (params["pn"]-1)*100 + (500 if params["fid"] == "f267" else 0)
            return [dict(f12=f"{i:06}", f14="A", f62=2000-i, f267=3000-i,
                         f2=10, f297=20261228) for i in range(start, start+100)]
        with patch("eastmoney_flow.fetch", side_effect=page):
            day, one, three, market, quotes, src = stock_screen.flow_lists({"600000":{}})
        self.assertEqual((str(day),src,len(one),len(three)),("2026-12-28","东方财富",500,500))
        self.assertEqual(three[0]["mainMoney"],2500)
        self.assertEqual(market["600000"]["mainMoney"],-1e8)
        self.assertEqual(len(quotes),1001)

    @patch("ths_flow.rankings",side_effect=ValueError)
    def test_dual_rankings_fallback(self, ths):
        day = date(2026,12,25)
        with patch("eastmoney_flow.rankings",side_effect=ValueError), patch(
                "stock_screen.ranking",return_value=(day,[])) as rank, patch(
                "flow_history.market",return_value={}):
            self.assertEqual(stock_screen.flow_lists({})[-1],"牛牛股")
            self.assertEqual([x.args[0] for x in rank.call_args_list],[1,3])

    def test_review_without_rank_or_expiry(self):
        row = dict(code="600000", price=10, patterns=[], pick=False, rank=501, date="2026-12-28")
        bars = [[str(d.date()), 10, 10, 10, 10] for d in pd.bdate_range(end=row["date"], periods=25)]
        # Within 3 trading days after entry_day -> retained as watch_only
        info = dict(entry_day=bars[-4][0], entry_price=10, entry_patterns=["金叉起步"])
        def review():
            return selected_rows([], [], [], [row], {"600000": info}, row["date"], {"600000": bars})
        res = review()
        self.assertTrue(res and res[0]["watch_only"] and res[0]["watch_days"] == 3 and res[0]["watch_limit"] == 3)
        # After > 3 trading days without fresh pattern/flow pick -> removed
        info["entry_day"] = bars[-5][0]
        self.assertFalse(review())
        # Within 3 trading days, breaking MA20 two days in a row or dropping >= 8% exits immediately
        info["entry_day"] = bars[-4][0]
        row["price"] = bars[-1][2] = 9.6
        self.assertTrue(review())
        bars[-2][2] = 9.6
        self.assertFalse(review())
        info["entry_day"] = row["date"]
        self.assertTrue(review())
        info["entry_day"] = bars[-4][0]
        bars[-2][2] = 10
        row["price"] = bars[-1][2] = 9.2
        self.assertFalse(review())

    def test_intraday_replaces_current_bar(self):
        from eastmoney_flow import update_bar
        old = dict(adjusted=[["2026-12-25",10,10,10,10]],volume={"2026-12-25":100})
        q = dict(f17=10,f2=10.2,f15=11,f16=9,f5=200,f18=10)
        args = date(2026,12,28),date(2023,12,28)
        first = update_bar(old,q,*args)
        again = update_bar(first,dict(q,f2=10.5),*args)
        self.assertEqual(len(again["adjusted"]),2)
        self.assertEqual(again["adjusted"][-1][2],10.5)
        self.assertIsNone(update_bar(old,dict(q,f18=9),*args))

    def test_stock_hourly_schedule(self):
        # 2026-12-28 is Monday; 2026-12-27 is Sunday
        mon = lambda h, m: datetime(2026, 12, 28, h, m, tzinfo=CHINA_TIME)
        sun = lambda h, m: datetime(2026, 12, 27, h, m, tzinfo=CHINA_TIME)
        self.assertTrue(etf_dashboard.stock_scheduled(mon(15, 30)))
        self.assertFalse(etf_dashboard.stock_scheduled(mon(14, 0)))
        self.assertFalse(etf_dashboard.stock_scheduled(sun(15, 30)))
        self.assertTrue(etf_dashboard.duckhead_scheduled(mon(17, 0)))
        self.assertFalse(etf_dashboard.duckhead_scheduled(mon(12, 0)))
        self.assertTrue(etf_dashboard.sector_scheduled(mon(9, 30)))
        self.assertTrue(etf_dashboard.sector_scheduled(mon(11, 30)))
        self.assertTrue(etf_dashboard.sector_scheduled(mon(15, 0)))
        self.assertFalse(etf_dashboard.sector_scheduled(mon(10, 15)))
        self.assertTrue(etf_dashboard.backtest_scheduled(mon(17, 0)))
        self.assertFalse(etf_dashboard.backtest_scheduled(mon(15, 0)))

        self.assertFalse(stock_screen.refresh_due({"updated": "2026-12-28 09:30"}, mon(13, 59)))
        self.assertTrue(stock_screen.refresh_due({"updated": "2026-12-28 09:30"}, mon(14, 0)))
        self.assertFalse(stock_screen.refresh_due({"updated": "2026-12-28 14:01"}, mon(15, 35)))
        self.assertFalse(stock_screen.refresh_due({"updated": "2026-12-25 14:01"}, sun(16, 0)))

    def test_min_price_filter(self):
        for price, excluded in [(4.99, True), (1.20, True), (5.00, False), (5.01, False)]:
            row = dict(code="600001", name="测试股", date="2026-12-29", price=price, patterns=["金叉起步"])
            apply_selection(row, "2026-12-29")
            self.assertEqual(row["price_excluded"], excluded)
            self.assertEqual(row["pick"], not excluded)

    def test_min_turnover_filter(self):
        for turnover, excluded in [(0.0, True), (0.49, True), (0.50, False), (1.25, False)]:
            row = dict(code="600001", name="测试股", date="2026-12-29", price=10.0, turnover=turnover, patterns=["金叉起步"])
            apply_selection(row, "2026-12-29")
            self.assertEqual(row["low_turnover_excluded"], excluded)
            self.assertEqual(row["pick"], not excluded)

    def test_sector_screen_noise_and_evaluate(self):
        import sector_screen
        self.assertTrue(sector_screen.is_noise_sector("昨日连板"))
        self.assertTrue(sector_screen.is_noise_sector("ST股"))
        self.assertFalse(sector_screen.is_noise_sector("半导体"))
        days = pd.bdate_range(end="2026-12-29", periods=60).strftime("%Y-%m-%d")
        bars = [[d, 1000.0, 1000.0, 1005.0, 995.0] for d in days]
        vol = {d: 10000.0 for d in days}
        row = sector_screen.evaluate_sector(
            dict(code="pt01801750", name="计算机", board_type="行业", turnover=3.5, leader="示例"),
            dict(adjusted=bars, volume=vol, turnover={days[-1]: 3.5}),
            "2026-12-29",
        )
        self.assertEqual(row["code"], "pt01801750")
        self.assertEqual(row["board_type"], "行业")
        self.assertEqual(len(row["kline60"]), 60)
        self.assertEqual(sector_screen._calc_percentile([10, 20, 30, 40, 50], 20), 40.0)
        self.assertEqual(sector_screen._calc_percentile([-5, 10, 20, 30, 40, 50], 10), 20.0)

    def test_tushare_bottom_accumulation_slow_volume(self):
        import tushare_factor_screen as tfs
        base_item = dict(
            close=12.0, pct_chg=2.1, volume_ratio=1.45,
            ma_qfq_5=11.8, ma_qfq_20=11.6, ma_qfq_60=11.5,
            boll_upper_qfq=12.4, boll_mid_qfq=11.6, boll_lower_qfq=10.8,
            bias2_qfq=3.4, mfi_qfq=58.0,
        )
        good_f5 = dict(flow5=0.45, pos_days=4, lg_flow5=0.32)
        good_vt = dict(vol_step=1.55, max_vr_4d=2.1, ret10=5.2, up_dn_ratio=1.35)
        combos, _ = tfs._evaluate_factor_combos(base_item, 0.12, 0.30, good_f5, good_vt)
        self.assertIn("底部吸筹缓放量", combos)

        # Reject 1-day blow-off spike (max_vr_4d > 3.2)
        spike_vt = dict(good_vt, max_vr_4d=4.5)
        combos2, _ = tfs._evaluate_factor_combos(base_item, 0.12, 0.30, good_f5, spike_vt)
        self.assertNotIn("底部吸筹缓放量", combos2)

        # Reject high-position chase (ret10 > 12%)
        high_vt = dict(good_vt, ret10=18.5)
        combos3, _ = tfs._evaluate_factor_combos(base_item, 0.12, 0.30, good_f5, high_vt)
        self.assertNotIn("底部吸筹缓放量", combos3)

    def test_duckhead_requires_two_distinct_patterns(self):
        for patterns in ([], ["超跌远离套牢"], ["老鸭头"], ["老鸭头", " 老鸭头 ", ""]):
            self.assertFalse(duckhead_screen.has_multiple_patterns(patterns))
        pair = ["超跌远离套牢", "低位试盘消化"]
        self.assertTrue(duckhead_screen.eligible_patterns(dict(patterns=pair)))
        watch = dict(watch_only=True, entry_patterns=pair, patterns=[])
        self.assertTrue(duckhead_screen.eligible_patterns(watch))
        self.assertFalse(duckhead_screen.eligible_patterns(dict(watch, patterns=["老鸭头"])))
        self.assertFalse(duckhead_screen.eligible_patterns(dict(watch, entry_patterns=["老鸭头"])))
        self.assertFalse(duckhead_screen.eligible_patterns(dict(watch, watch_only=False)))

    def test_hk_one_year_unlock_risk(self):
        today = date(2026, 12, 31)
        self.assertEqual(stock_risks.hk_unlock_date("2026-01-02"), date(2027, 1, 2))
        self.assertEqual(stock_risks.hk_unlock_date("20240229"), date(2025, 2, 28))
        res = stock_risks.screen_hk_risks(
            {"06082.HK": "壁仞科技", "03317.HK": "迅策", "06809.HK": "澜起科技"},
            today,
            list_dates={"06082.HK": "2026-01-02", "03317.HK": "2025-12-30", "06809.HK": "2026-02-09"},
        )
        self.assertEqual([r["kind"] for r in res["06082.HK"]], ["港股周年解禁"])
        self.assertEqual([r["kind"] for r in res["03317.HK"]], ["港股周年解禁"])
        self.assertEqual(res["06809.HK"], [])

    def test_my_factor_score(self):
        # Sweet-spot start (+4% week, +6% month), 3 patterns, hot sector, 180B cap
        ideal = dict(week=4.0, gain20=6.0, patterns=["底部倍量横盘", "N字前两笔", "量价齐升(未透支)"],
                     hot_sector=True, hot_sectors=["半导体"], cap=180.0)
        s_ideal, _ = duckhead_screen.compute_my_score(ideal)
        self.assertGreaterEqual(s_ideal, 85.0)

        # Overextended rally (+14% week, +18% month) scores much lower than early start
        over = dict(ideal, week=14.0, gain20=18.0)
        s_over, _ = duckhead_screen.compute_my_score(over)
        self.assertLess(s_over, s_ideal - 15.0)

        # Mega-cap (2500B) scores lower than 100-300B sweet-spot
        mega = dict(ideal, cap=2500.0)
        s_mega, _ = duckhead_screen.compute_my_score(mega)
        self.assertLess(s_mega, s_ideal - 10.0)

        # Non-hot sector scores lower than hot sector
        cold = dict(ideal, hot_sector=False, hot_sectors=[])
        s_cold, _ = duckhead_screen.compute_my_score(cold)
        self.assertLess(s_cold, s_ideal - 10.0)

        # Recent >=5% big yang gets +8 bonus; no medium yang (<3%) gets -15 penalty
        base = dict(week=4.0, gain20=6.0, patterns=["底部倍量横盘", "N字前两笔"],
                    hot_sector=False, hot_sectors=[], cap=180.0)
        s_mid, _ = duckhead_screen.compute_my_score(dict(base, recent_yang_pct=3.8))
        s_big, d_big = duckhead_screen.compute_my_score(dict(base, recent_yang_pct=7.5))
        s_flat, d_flat = duckhead_screen.compute_my_score(dict(base, recent_yang_pct=1.6))
        self.assertEqual(s_big, s_mid + 8.0)
        self.assertEqual(s_flat, s_mid - 15.0)
        self.assertIn("阳+8", d_big)
        self.assertIn("无中阳-15", d_flat)

    def test_half_year_wash_launch(self):
        import numpy as np
        import pandas as pd
        import stock_patterns
        # 1. Wavy-declining halving -> pit undercut -> bottom volume yang -> ready-to-launch
        tpl_1y = np.array([
            0.5233, 0.6334, 1.0, 0.8128, 0.8314, 0.7338, 0.9112, 0.6457, 0.8749, 0.6107,
            0.5561, 0.5818, 0.6036, 0.6141, 0.7154, 0.6078, 0.5541, 0.4516, 0.2741, 0.3454,
            0.2247, 0.2275, 0.2091, 0.2034, 0.3921, 0.3608, 0.2278, 0.3118, 0.2601, 0.2346,
            0.2676, 0.273, 0.1734, 0.1327, 0.161, 0.0876, 0.0, 0.1161, 0.1628, 0.0899,
        ])
        closes = 7.1 + 7.4 * np.interp(np.linspace(0, 1, 240), np.linspace(0, 1, 40), tpl_1y)
        opens = np.concatenate([[closes[0]], closes[:-1]])
        highs = np.maximum(opens, closes) * 1.015
        lows = np.minimum(opens, closes) * 0.985
        vols = np.full(240, 100.0)
        vols[:30] = 280.0
        # Inject bottom volume yang bar right after the pit
        pit = int(np.argmin(lows[-40:-1])) + 200
        opens[pit + 2] = closes[pit + 1]
        closes[pit + 2] = closes[pit + 1] * 1.055
        highs[pit + 2] = closes[pit + 2] * 1.01
        vols[pit + 2] = 260.0
        m20 = pd.Series(closes).rolling(20).mean().to_numpy()
        self.assertTrue(stock_patterns.half_year_wash_launch(opens, closes, highs, lows, vols, m20))

        # 2. Reject when there is no bottom volume yang bar after the pit
        flat_vols = vols.copy()
        flat_vols[pit:] = 100.0
        self.assertFalse(stock_patterns.half_year_wash_launch(opens, closes, highs, lows, flat_vols, m20))

        # 3. Reject when drawdown from 1Y high is shallow (not halved)
        shallow_c = 12.0 + 2.0 * (closes - closes.min()) / (closes.max() - closes.min())
        shallow_o = np.concatenate([[shallow_c[0]], shallow_c[:-1]])
        shallow_h = np.maximum(shallow_o, shallow_c) * 1.01
        shallow_l = np.minimum(shallow_o, shallow_c) * 0.99
        shallow_m20 = pd.Series(shallow_c).rolling(20).mean().to_numpy()
        self.assertFalse(stock_patterns.half_year_wash_launch(shallow_o, shallow_c, shallow_h, shallow_l, vols, shallow_m20))

        # 4. Wavy-flat consolidation variant -> pit undercut -> bottom volume yang -> launch
        flat_1y = np.array([
            0.70, 0.88, 1.00, 0.86, 0.74, 0.64, 0.55, 0.48, 0.42, 0.38,
            0.32, 0.36, 0.42, 0.35, 0.28, 0.34, 0.40, 0.36, 0.29, 0.33,
            0.39, 0.34, 0.28, 0.35, 0.41, 0.36, 0.29, 0.34, 0.38, 0.32,
            0.26, 0.20, 0.14, 0.08, 0.02, 0.00, 0.12, 0.18, 0.16, 0.28,
        ])
        fc = 7.0 + 8.0 * np.interp(np.linspace(0, 1, 240), np.linspace(0, 1, 40), flat_1y)
        fo = np.concatenate([[fc[0]], fc[:-1]])
        fh = np.maximum(fo, fc) * 1.015
        fl = np.minimum(fo, fc) * 0.985
        fv = np.full(240, 100.0)
        fv[:30] = 260.0
        fpit = int(np.argmin(fl[-40:-1])) + 200
        fo[fpit + 3] = fc[fpit + 2]
        fc[fpit + 3] = fc[fpit + 2] * 1.06
        fh[fpit + 3] = fc[fpit + 3] * 1.01
        fv[fpit + 3] = 250.0
        fm20 = pd.Series(fc).rolling(20).mean().to_numpy()
        self.assertTrue(stock_patterns.half_year_wash_launch(fo, fc, fh, fl, fv, fm20))

    def test_bottom_yang_shrink_pullback_holds_open(self):
        import pandas as pd
        import stock_patterns
        # 70-day downtrend to bottom, then big yang (O=5.8, C=6.4, V=1400), then 6-day shrinking pullback >= 5.8
        days = [d.date().isoformat() for d in pd.bdate_range("2026-09-01", periods=70)]
        bars = []
        vol = {}
        for i, day in enumerate(days[:63]):
            px = 9.0 - i * 0.05
            bars.append([day, px, px - 0.02, px + 0.05, px - 0.06])
            vol[day] = 400.0
        # Big yang ignition day (idx 63)
        bars.append([days[63], 5.77, 6.40, 6.60, 5.76])
        vol[days[63]] = 1400.0
        # 6-day shrinking pullback never closing below 5.77
        pull = [
            (6.37, 6.19, 6.40, 6.12, 690.0),
            (6.15, 6.06, 6.21, 6.02, 425.0),
            (6.08, 6.13, 6.21, 6.07, 410.0),
            (6.10, 5.99, 6.19, 5.95, 405.0),
            (6.00, 5.89, 6.05, 5.82, 418.0),
            (5.95, 5.90, 6.01, 5.82, 395.0),
        ]
        for day, (op, cl, hi, lo, vv) in zip(days[64:], pull):
            bars.append([day, op, cl, hi, lo])
            vol[day] = vv
        # Every single day of the shrinking pullback (day 1 through day 6) hits both N字前两笔 & 底部大阳缩量回调
        for end in range(65, 71):
            sig = stock_screen.signals(bars[:end], vol, "300253")
            self.assertIn(stock_patterns.N_TWO_LEGS, sig["patterns"], f"missing N字前两笔 at idx {end}")
            self.assertIn(stock_patterns.BOTTOM_YANG_SHRINK_PULLBACK, sig["patterns"], f"missing 底部大阳缩量回调 at idx {end}")
            self.assertTrue(duckhead_screen.has_multiple_patterns(sig["patterns"]))

        # Breaking below the big yang's open price (5.77 -> 5.60) disqualifies 底部大阳缩量回调
        broken = [list(b) for b in bars]
        broken[-1][2] = 5.60
        broken[-1][4] = 5.55
        sig_broken = stock_screen.signals(broken, vol, "300253")
        self.assertNotIn(stock_patterns.BOTTOM_YANG_SHRINK_PULLBACK, sig_broken["patterns"])

    def test_hk_tushare_factor_computation(self):
        import pandas as pd
        import tushare_factor_screen as tfs
        days = [d.date().isoformat() for d in pd.bdate_range("2026-06-01", periods=90)]
        bars, vol = [], {}
        for i, day in enumerate(days):
            wiggle = 0.25 if i % 3 != 0 else -0.20
            base = 20.0 + 0.05 * i + wiggle
            if i == 89:
                base = bars[-1][2] * 1.025
            bars.append([day, base * 0.995, base, base * 1.01, base * 0.99])
            vol[day] = 1_000_000.0 * (1.8 if i >= 86 else 1.0)
        q = dict(pe=14.5, pb=1.8, turnover=1.2, cap=220.0, float_cap=200.0)
        item, vt, price_pct, ret1m = tfs._compute_hk_factors(bars, vol, q)
        self.assertIsNotNone(item)
        self.assertGreater(item["ma_qfq_5"], item["ma_qfq_20"])
        self.assertGreater(item["ma_qfq_20"], item["ma_qfq_60"])
        self.assertGreater(item["macd_qfq"], 0)
        self.assertGreater(vt["vol_step"], 1.5)
        self.assertGreater(price_pct, 85.0)
        self.assertGreater(ret1m, 0.0)
        combos, _ = tfs._evaluate_factor_combos(item, 0.25, 0.50, dict(flow5=0.8, lg_flow5=0.8, pos_days=4), vt)
        self.assertTrue(any(c in combos for c in ("多头趋势加速", "低估值资金共振")), f"got combos={combos}, item={item}")

    def test_chip_activation_hill(self):
        import pandas as pd
        import stock_patterns
        # 180d history: long decline from 30 -> 14, quiet flat bottom, sharp 6d spike 14->24 on 10x vol,
        # rapid 13d shrinking retracement back to 16.25, then bullish stabilization bar
        days = [d.date().isoformat() for d in pd.bdate_range("2026-03-01", periods=180)]
        bars, vol = [], {}
        for i, day in enumerate(days):
            if i < 120:
                px = 30.0 - 0.13 * i  # 30 -> 14.4
                vv = 120.0
            elif i < 160:
                px = 14.2 + (0.2 if i % 2 == 0 else -0.2)  # quiet low base
                vv = 100.0
            elif i < 166:
                # 6-day steep spike 14.2 -> 24.0 (+69%) on 10x volume burst
                px = 14.5 + (i - 159) * 1.6
                vv = 950.0 if i >= 162 else 550.0
            elif i < 179:
                # 13-day shrinking retracement 23.5 -> 15.8
                step = (23.5 - 15.8) / 13.0
                px = 23.5 - (i - 165) * step
                vv = max(140.0, 600.0 - (i - 165) * 38.0)
            else:
                # Right-foot stabilization yang bar
                px = 16.25
                vv = 180.0
            op = px * 0.99 if i == 179 else px * 1.005
            bars.append([day, op, px, max(op, px) * 1.01, min(op, px) * 0.99])
            vol[day] = vv
        sig = stock_screen.signals(bars, vol, "300413")
        self.assertIn(stock_patterns.CHIP_ACTIVATION_HILL, sig["patterns"])
        self.assertTrue(duckhead_screen.has_multiple_patterns([stock_patterns.CHIP_ACTIVATION_HILL]))

        # Reject when there was no volume burst during the hill
        flat_vol = {d: 100.0 for d in days}
        self.assertNotIn(stock_patterns.CHIP_ACTIVATION_HILL, stock_screen.signals(bars, flat_vol, "300413")["patterns"])

        # Reject when price is still high near the hill peak (no deep retracement)
        high_bars = [list(b) for b in bars]
        high_bars[-1] = [days[-1], 22.8, 23.2, 23.5, 22.7]
        self.assertNotIn(stock_patterns.CHIP_ACTIVATION_HILL, stock_screen.signals(high_bars, vol, "300413")["patterns"])

    def test_duckhead_requires_two_week_4pct_yang(self):
        import pandas as pd
        days = [d.date().isoformat() for d in pd.bdate_range("2026-10-01", periods=30)]
        # All daily gains < 3% -> rejected by has_two_week_mid_yang
        flat_bars = [[d, 10.0, 10.0 + (i % 2) * 0.15, 10.2, 9.95] for i, d in enumerate(days)]
        r_flat = dict(code="000875")
        self.assertFalse(duckhead_screen.has_two_week_mid_yang(r_flat, flat_bars))
        # Inject one +4.5% bullish candle 5 sessions ago -> accepted
        active_bars = [list(b) for b in flat_bars]
        active_bars[-5] = [days[-5], 10.05, 10.48, 10.55, 10.02]
        r_active = dict(code="300253")
        self.assertTrue(duckhead_screen.has_two_week_mid_yang(r_active, active_bars))
        self.assertGreaterEqual(r_active["recent_yang_10d"], 4.0)


if __name__ == "__main__":
    unittest.main()
