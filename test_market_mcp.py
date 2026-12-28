from unittest import TestCase
from unittest.mock import patch, Mock
from datetime import date
import pandas as pd
import market_mcp
import sxfeed


class ProviderTests(TestCase):
    @patch("sxfeed._relay_api")
    @patch("market_mcp.configured",return_value=True)
    @patch("market_mcp.query")
    def test_direct_first(self, query, configured, relay):
        query.return_value=[dict(ts_code="510300.SH",trade_date="20261228",close=3.97)]
        data=sxfeed.api("fund_daily",ts_code="510300.SH",trade_date="20261228")
        self.assertEqual(data.attrs["provider"],"Tushare MCP")
        self.assertEqual(data.iloc[0].close,3.97)
        relay.assert_not_called()

    @patch("sxfeed._relay_api",return_value=pd.DataFrame([dict(close=1)]))
    @patch("sxfeed.ROOT")
    @patch("market_mcp.configured",return_value=True)
    @patch("market_mcp.query")
    def test_failover(self, query, configured, root, relay):
        query.side_effect=[[],RuntimeError(),[dict(trade_date="19991231")]]
        for _ in range(3):
            self.assertEqual(sxfeed.api("daily",trade_date="20261228").iloc[0].close,1)
        self.assertEqual(relay.call_count,3)

    @patch("market_mcp.query")
    def test_realtime_date_guard(self, query):
        q=dict(ts_code="000001.SZ",trade_time="2026-12-28 10:01:02",pre_close=10,close=11,low=10,high=11)
        query.return_value=[q]
        self.assertEqual(market_mcp.realtime(["000001"],date(2026,12,28))["000001"][-1],"100102")
        self.assertFalse(market_mcp.realtime(["000001"],date(2026,12,29)))

    def test_denied_cooldown(self):
        client=object.__new__(market_mcp.Client)
        client.rpc=Mock(return_value=dict(content=[dict(text="40203")]))
        with patch.dict(market_mcp._retry_at,{}),patch.object(market_mcp._local,'client',client,create=True):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    market_mcp.query('test_denied')
            client.rpc.assert_called_once()
