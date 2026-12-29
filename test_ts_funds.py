import unittest
from ts_funds import funds,trend,center,assess

class TestFunds(unittest.TestCase):
    def test_distinct_measures(self):
        flow=dict(buy_sm_amount=10000,buy_md_amount=20000,buy_lg_amount=30000,
                  buy_elg_amount=40000,sell_lg_amount=60000,sell_elg_amount=20000,net_mf_amount=2000)
        r=funds([{'000001':flow}]*3)['000001']
        self.assertEqual([r[k] for k in ('buy1','main1','active1','buy3','main3','active3')],[10,-1,.2,30,-3,.6])

    def test_steady_volume(self):
        def signal(vols):
            return trend([dict(vol=x,amount=10*x) for x in vols+[100]*8])
        self.assertTrue(signal([125,120,110])['volume_ok'])
        self.assertFalse(signal([300,100,100])['volume_ok'])
        self.assertFalse(signal([160,100,100])['volume_ok'])
        self.assertFalse(signal([100,100,100])['volume_ok'])
        self.assertFalse(trend([])['volume_ok'])

    def test_vwap_from_cumulative_turnover(self):
        morning=[f'{930+i:04d} 10 {i+1} {(i+1)*1000}' for i in range(100)]
        pm=[f'{1300+i:04d} 11 {101+i} {100000+(i+1)*1100}' for i in range(100)]
        pm.append('1500 11 201 211100')
        self.assertEqual(center(morning+pm),10)
        self.assertIsNone(center(morning))

    def test_divergence(self):
        r=dict(lists=['buy1','buy3'],ret1=1,ret3=3,main1=1,main3=1,active1=1,active3=1,volume_ok=True,
               volume_note='温和放量',shift=.2)
        assess(r)
        self.assertTrue(r['confirmed'])
        for changes in [dict(main1=-1),dict(main3=-1),dict(ret1=0),dict(ret3=-1),
                        dict(active3=-1),dict(shift=None),dict(shift=-1),dict(active1=-1),dict(volume_ok=False),
                        dict(ret3=20.5),dict(week=21.0),dict(gain=29.0),dict(bias20=18.5),dict(ret1=9.8,week=13.0)]:
            case=dict(r,**changes)
            assess(case)
            self.assertFalse(case['confirmed'],changes)

    def test_healthy_volume_price_pattern(self):
        import numpy as np, pandas as pd
        from stock_patterns import healthy_volume_price
        n = 25
        # Mild base followed by steady 3-day rising price + moderate volume expansion
        c = np.array([10.0]*16 + [10.05, 10.0, 10.08, 10.02, 10.10, 10.12, 10.30, 10.52, 10.75])
        o = c - 0.08
        h = c + 0.06
        l = o - 0.05
        v = np.array([1000.0]*16 + [980, 900, 1020, 880, 1010, 960, 1300, 1500, 1750])
        m5, m10, m20 = [pd.Series(c).rolling(k).mean().to_numpy() for k in (5, 10, 20)]
        self.assertTrue(healthy_volume_price(o, c, h, l, v, m5, m10, m20))
        # Overextended surge (+22% in 3 days) should NOT pass
        c_hot = c.copy()
        c_hot[-3:] = [10.9, 11.8, 12.6]
        o_hot = c_hot - 0.1
        m5h, m10h, m20h = [pd.Series(c_hot).rolling(k).mean().to_numpy() for k in (5, 10, 20)]
        self.assertFalse(healthy_volume_price(o_hot, c_hot, c_hot+0.1, o_hot-0.1, v, m5h, m10h, m20h))

    def test_far_from_trapped_chips(self):
        from ts_funds import apply_chip_metrics
        # 1) Trapped 25% with only +10% headroom (not > 10%) -> excluded
        r1 = dict(price=10.0)
        apply_chip_metrics(r1, dict(winner_rate=75.0, weight_avg=9.5, cost_85pct=11.0), '20261225')
        self.assertIsNotNone(r1['chip_risk'])
        self.assertFalse(r1['chip_clear'])
        # 2) Heavy trapped 90% but headroom +13.6% (> 10%) -> allowed & chip_clear
        r2 = dict(price=10.0)
        apply_chip_metrics(r2, dict(winner_rate=10.0, weight_avg=11.36, cost_85pct=13.5), '20261225')
        self.assertIsNone(r2['chip_risk'])
        self.assertTrue(r2['chip_clear'])
        # 3) Very light overhead chips (winner_rate 92%, headroom +10%) -> far from trapped chips
        r3 = dict(price=10.0)
        apply_chip_metrics(r3, dict(winner_rate=92.0, weight_avg=9.0, cost_95pct=11.0), '20261225')
        self.assertIsNone(r3['chip_risk'])
        self.assertTrue(r3['chip_clear'])

    def test_low_position_test_and_digest_strategy(self):
        from ts_funds import assess, apply_chip_metrics
        from stock_patterns import LOW_TEST_DIGEST
        # Modeled on 688382 益方生物-U on 2026-12-28: low percentile, huge vol, gap-up pullback digesting trapped zone
        r = dict(
            lists=['main1', 'main3'], patterns=[LOW_TEST_DIGEST],
            percentile=1.03, gain20=-11.0, gain60=-41.0, price=10.42,
            main1=0.22, active1=0.08, main3=0.19, active3=-0.02,
            ret1=2.56, ret3=-0.76, vol_step=1.72, amt_step=1.65, peak_vol=3.19,
            volume_ok=False, volume_note='单日突放量', shift=-1.2,
        )
        apply_chip_metrics(r, dict(winner_rate=22.39, weight_avg=11.84, cost_50pct=10.8, cost_85pct=12.8, cost_95pct=16.0), '20261228')
        self.assertIsNone(r['chip_risk'])
        assess(r)
        self.assertTrue(r['confirmed'])
        self.assertEqual(r['flow_state'], '低位放量消化套牢')
        # If daily net flow is negative, still blocked
        r_bad = dict(r, main1=-0.1)
        assess(r_bad)
        self.assertFalse(r_bad['confirmed'])

    def test_deep_drop_rebound_space_strategy(self):
        from ts_funds import assess, apply_chip_metrics
        from stock_patterns import DEEP_DROP_SPACE
        # Modeled on 688041 海光信息: sharp drop far below trapped chips (+24.5% headroom), main1 > 0
        r = dict(
            lists=['main1'], patterns=[DEEP_DROP_SPACE],
            percentile=33.1, gain20=-11.8, gain60=-26.8, bias20=-9.67, price=176.11,
            main1=0.24, active1=-0.15, main3=-1.2, active3=-2.0,
            ret1=-2.7, ret3=-2.7, vol_step=0.8, amt_step=0.78, peak_vol=0.9,
            volume_ok=False, volume_note='量额未温和放大', shift=-0.5,
        )
        apply_chip_metrics(r, dict(winner_rate=14.85, weight_avg=219.21, cost_50pct=198.0, cost_85pct=281.6, cost_95pct=352.0), '20261228')
        self.assertIn(DEEP_DROP_SPACE, r['patterns'])
        self.assertTrue(r['chip_clear'])
        self.assertIsNone(r['chip_risk'])
        assess(r)
        self.assertTrue(r['confirmed'])
        self.assertEqual(r['flow_state'], '超跌低吸 · 空间充裕')
        # If chip headroom is too tight (<15%), DEEP_DROP_SPACE is revoked
        r_tight = dict(r, patterns=[DEEP_DROP_SPACE], price=205.0)
        apply_chip_metrics(r_tight, dict(winner_rate=25.0, weight_avg=219.21, cost_50pct=210.0, cost_85pct=281.6, cost_95pct=352.0), '20261228')
        self.assertNotIn(DEEP_DROP_SPACE, r_tight['patterns'])
