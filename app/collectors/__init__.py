"""資料收集層。每個 collector 抓一個來源,寫進 cache。

失敗不拖垮其他源:base.Collector.run 會吞例外並保留舊快取。
"""
from .air import AirQualityCollector
from .asset_history import AssetHistoryCollector
from .funds import FundsCollector
from .fx import FxCollector
from .routine import RoutineCollector
from .steam import SteamCollector
from .stocks import StocksCollector
from .weather import WeatherCollector

COLLECTORS = [
    WeatherCollector(),
    AirQualityCollector(),
    RoutineCollector(),
    SteamCollector(),
    StocksCollector(),
    FundsCollector(),
    FxCollector(),
    AssetHistoryCollector(),
]

# Claude / Codex / OpenRouter 程式與設定保留，目前看板改顯示資產走勢故不註冊排程。
