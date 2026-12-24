# ETF 技术看板

跟踪沪深场内 ETF 的分钟报价、量能、均线、MACD 交叉和背离。看板提供涨跌榜、十日蜡烛图和次日表现回测。

## Windows 快速启动

1. 使用 Python 3.12，在项目目录执行 `python -m pip install -r requirements.txt`。
2. 在项目根目录新建纯文本文件 `.sxdata-token`，只填入自己的 SXData 接口令牌。行情请求通过 HTTPS 发往 `tus.sxdata.top`。
3. 首次运行先执行 `python etf_analysis.py --source sxdata --no-ai --html etf_report.html` 生成本地报告。首次下载历史数据需要一些时间。
4. 双击 `ETF.cmd`，或运行 `python etf_dashboard.py`。打开 [本地看板](http://127.0.0.1:18751/)，保持服务窗口运行。

交易时段每分钟更新，可手动刷新。行情缺失时请查看各行时间。自选代码在 `etf_analysis.py` 的 `WATCHLIST` 中。

## 数据和回测

历史行情和回测明细保存在 `.sx-cache/YYYYMMDD/`。项目不包含本机令牌、缓存、行情报告或账户配置。默认看板不需要 OpenAI 密钥。可选的其他行情源、模型解读和 MCP 模式需要另装相应依赖。

独立研究脚本使用指定日期的历史快照，部分脚本固定为 20261224。复现实验前请检查脚本日期和输入文件。历史统计不能保证未来收益。
