"""總資產（台股＋基金）每日歷史 collector。

每天收盤後抓取 TWSE `STOCK_DAY`（台股收盤價）與 FundClear 歷史淨值
（優先 `fund-basic/query-nav-value/picture`，失敗時降級 `query-five-dates`），
依目前持股與基金設定計算每日總額並寫入 `data/asset_history.json`。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from .. import asset_history, cache, funds, holdings
from ..net import client
from .base import Collector
from .funds import BROWSER, DATE_KEYS, FC, FC_HEADERS, _num, fetch_fx

log = logging.getLogger("collector")

TWSE_DAY_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"


async def _fetch_twse_month(c, code: str, yyyymm01: str) -> dict[str, float]:
    """向 TWSE 查詢單檔台股指定月份的每日收盤價 → {YYYY-MM-DD: close}。"""
    try:
        r = await c.get(
            TWSE_DAY_URL,
            params={"date": yyyymm01, "stockNo": code, "response": "json"},
            headers=BROWSER,
            timeout=15,
        )
        if r.status_code != 200:
            return {}
        j = r.json()
        if j.get("stat") != "OK":
            return {}
    except Exception:  # noqa: BLE001 - 單月/單檔容錯
        log.warning("asset_history: TWSE STOCK_DAY failed for %s (%s)", code, yyyymm01)
        return {}

    out: dict[str, float] = {}
    for row in j.get("data") or []:
        parts = str(row[0]).split("/")
        if len(parts) == 3:
            try:
                y = int(parts[0]) + 1911
                iso = f"{y:04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
            except ValueError:
                continue
            price = _num(row[6])
            if price is not None:
                out[iso] = price
    return out


async def _fetch_fund_five_dates(c, site: str, code: str) -> dict[str, float]:
    """備援：向 FundClear 查詢最近 5 個淨值日 → {YYYY-MM-DD: nav}。"""
    body = {
        "queryType": "0",
        "searchName": code,
        "fundClassCode": "",
        "_pageNum": 1,
        "_pageSize": 10,
    }
    body.update(
        {"orgId": "", "fundNo": ""} if site == "onshore" else {"organizeCode": "", "fundCode": ""}
    )
    try:
        r = await c.post(
            FC + f"/api/{site}/nav-profit/query-five-dates",
            json=body,
            headers={**BROWSER, **FC_HEADERS},
            timeout=15,
        )
        if r.status_code != 200:
            return {}
        d = (r.json() or {}).get("data") or {}
    except Exception:  # noqa: BLE001 - 單檔容錯
        log.warning("asset_history: FundClear five-dates failed for %s/%s", site, code)
        return {}

    dates = d.get("dateList") or []
    row = next(
        (x for x in d.get("offshoreQueryResultVO") or []
         if code in (x.get("fundCode"), x.get("fnFundNo"))),
        None,
    )
    if not row:
        return {}

    out: dict[str, float] = {}
    for i, key in enumerate(DATE_KEYS):
        if i >= len(dates):
            break
        nav = _num(row.get(key))
        if nav is not None:
            out[dates[len(dates) - 1 - i].replace("/", "-")] = nav
    return out


async def _fetch_fund_history(c, site: str, code: str, *, lookback_days: int = 45) -> dict[str, float]:
    """向 FundClear 查詢近 `lookback_days` 日曆天的歷史淨值 → {YYYY-MM-DD: nav}。"""
    now = datetime.now(holdings.TPE)
    body = {
        "fundCode": code,
        "startDate": (now - timedelta(days=lookback_days)).strftime("%Y/%m/%d"),
        "endDate": now.strftime("%Y/%m/%d"),
    }
    try:
        r = await c.post(
            FC + f"/api/{site}/fund-basic/query-nav-value/picture",
            json=body,
            headers={**BROWSER, **FC_HEADERS},
            timeout=15,
        )
        if r.status_code == 200:
            rows = r.json()
            if isinstance(rows, list):
                out: dict[str, float] = {}
                for row in rows:
                    dt = (row.get("navDate") or "").replace("/", "-")
                    nav = _num(row.get("nav"))
                    if dt and nav is not None:
                        out[dt] = nav
                if out:
                    return out
    except Exception:  # noqa: BLE001 - 單檔容錯，退回五日查詢
        log.warning("asset_history: FundClear picture failed for %s/%s", site, code)

    return await _fetch_fund_five_dates(c, site, code)


def _recent_months(now: datetime) -> list[str]:
    """回傳涵蓋至少近 1 個月交易日所需的 YYYYMM01 清單（由舊到新）。"""
    m0 = now.replace(day=1)
    m1 = (m0 - timedelta(days=1)).replace(day=1)
    months = [m1.strftime("%Y%m01"), m0.strftime("%Y%m01")]
    # 月初交易日極少時，多補抓前兩個月以確保湊滿 22 個交易日
    if now.day <= 7:
        m2 = (m1 - timedelta(days=1)).replace(day=1)
        months.insert(0, m2.strftime("%Y%m01"))
    return months


class AssetHistoryCollector(Collector):
    source = "asset_history"
    interval_seconds = 12 * 3600
    cron_hour = "14,22"
    cron_minute = 15

    async def fetch(self) -> dict:
        h_cfg = holdings.load()
        f_cfg = funds.load()
        stock_list = h_cfg.get("holdings") or []
        fund_list = f_cfg.get("funds") or []

        now = datetime.now(holdings.TPE)
        months = _recent_months(now)

        stock_series: dict[str, dict[str, float]] = {}
        fund_series: dict[str, dict[str, float]] = {}

        async with client() as c:
            for h in stock_list:
                code = h["code"]
                merged: dict[str, float] = {}
                for ym in months:
                    merged.update(await _fetch_twse_month(c, code, ym))
                    await asyncio.sleep(0.35)
                stock_series[code] = merged

            for f in fund_list:
                code, site = f.get("fundclear_code"), f.get("site")
                if code and site:
                    fund_series[f["isin"]] = await _fetch_fund_history(c, site, code)
                    await asyncio.sleep(0.35)

        # 外幣基金匯率（全部為 TWD 時不需查）
        fx: dict[str, float] = {"TWD": 1.0}
        if any(f.get("currency") not in (None, "TWD") for f in fund_list):
            funds_c = cache.get("funds")
            cached_fx = (funds_c["payload"].get("fx") or {}) if funds_c else {}
            fx.update({k: v for k, v in cached_fx.items() if isinstance(v, (int, float))})
            try:
                live_fx = await fetch_fx()
                fx.update({k: v for k, v in live_fx.items() if isinstance(v, (int, float))})
            except Exception:  # noqa: BLE001 - 沿用快取匯率
                pass

        # 取最近 DEFAULT_DAYS（約 1 個月）的台股交易日
        all_stock_dates = sorted({dt for s in stock_series.values() for dt in s})
        if not all_stock_dates:
            raise RuntimeError("無法取得台股歷史收盤價")
        target_dates = all_stock_dates[-asset_history.DEFAULT_DAYS:]

        # 備援：每檔最新快取價
        stocks_c = cache.get("stocks")
        fallback_stock = {
            i["code"]: i["price"]
            for i in ((stocks_c["payload"].get("items") or []) if stocks_c else [])
            if i.get("price")
        }
        funds_c = cache.get("funds")
        fallback_fund = {
            i["isin"]: i["nav"]
            for i in ((funds_c["payload"].get("items") or []) if funds_c else [])
            if i.get("nav")
        }

        entries: list[dict] = []
        for dt in target_dates:
            stk_total = 0.0
            for h in stock_list:
                code, sh = h["code"], h["shares"]
                s = stock_series.get(code) or {}
                price = s.get(dt)
                if price is None and s:
                    earlier = [d for d in s if d <= dt]
                    price = s[max(earlier)] if earlier else s[min(s)]
                if price is None:
                    price = fallback_stock.get(code)
                if price is not None:
                    stk_total += price * sh

            fnd_total = 0.0
            fund_approx = False
            for f in fund_list:
                isin, units = f["isin"], f["units"]
                rate = fx.get(f.get("currency") or "TWD")
                if not isinstance(rate, (int, float)):
                    continue
                s = fund_series.get(isin) or {}
                nav = s.get(dt)
                if nav is None:
                    fund_approx = True
                    if s:
                        earlier = [d for d in s if d <= dt]
                        nav = s[max(earlier)] if earlier else s[min(s)]
                    else:
                        nav = fallback_fund.get(isin)
                if nav is not None:
                    fnd_total += nav * units * rate

            entries.append({
                "date": dt,
                "stock": round(stk_total),
                "fund": round(fnd_total),
                "total": round(stk_total) + round(fnd_total),
                "fund_approx": fund_approx,
            })

        return asset_history.upsert_days(entries)
