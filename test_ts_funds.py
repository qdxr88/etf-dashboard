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
                        dict(ret3=15.5),dict(week=21.0),dict(gain=29.0),dict(bias20=18.5),dict(ret1=9.8,week=13.0)]:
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
        # 1) Trapped 25% with only +6% headroom -> excluded (too close to trapped chips)
        r1 = dict(price=10.0)
        apply_chip_metrics(r1, dict(winner_rate=75.0, weight_avg=9.5, cost_85pct=10.6), '20261225')
        self.assertIsNotNone(r1['chip_risk'])
        self.assertFalse(r1['chip_clear'])
        # 2) Trapped 30% but headroom +20% -> far from trapped chips, preferred
        r2 = dict(price=10.0)
        apply_chip_metrics(r2, dict(winner_rate=70.0, weight_avg=12.0, cost_85pct=13.5), '20261225')
        self.assertIsNone(r2['chip_risk'])
        self.assertTrue(r2['chip_clear'])
        # 3) Very light overhead chips (winner_rate 92%, headroom +10%) -> far from trapped chips
        r3 = dict(price=10.0)
        apply_chip_metrics(r3, dict(winner_rate=92.0, weight_avg=9.0, cost_95pct=11.0), '20261225')
        self.assertIsNone(r3['chip_risk'])
        self.assertTrue(r3['chip_clear'])
