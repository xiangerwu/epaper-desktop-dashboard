"""總資產（台股＋基金）每日歷史紀錄與單線輪播折線圖 view-model。

歷史檔存於 `data/asset_history.json`，由 `collectors/asset_history.py` 每天收盤後
自動更新（同日覆寫最新值，最多保留 60 個交易日）。首次啟動或歷史不足 1 個月時會自動回填。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .config import DATA_DIR
from .holdings import MINUS, TPE, write_json_atomic

HISTORY_FILE = DATA_DIR / "asset_history.json"
DEFAULT_DAYS = 22  # 約 1 個月交易日
MAX_STORED_DAYS = 60


def load() -> dict:
    """讀取資產歷史檔；不存在或格式異常時回傳空結構。"""
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    days = data.get("days")
    if not isinstance(days, list):
        days = []
    clean = [
        d for d in days
        if isinstance(d, dict) and isinstance(d.get("date"), str)
        and isinstance(d.get("total"), (int, float))
    ]
    clean.sort(key=lambda x: x["date"])
    return {
        "version": 1,
        "updated_at": data.get("updated_at"),
        "days": clean,
    }


def upsert_days(entries: list[dict], max_days: int = MAX_STORED_DAYS) -> dict:
    """依日期合併更新歷史紀錄，保留最近 `max_days` 筆並原子寫入磁碟。"""
    cur = load()
    by_date: dict[str, dict] = {d["date"]: d for d in cur["days"]}
    for item in entries:
        dt = item.get("date")
        if not isinstance(dt, str):
            continue
        old = by_date.get(dt)
        # 若舊資料該日已有真實基金值，而新資料是近似補齊，保留舊的真實基金值
        if old and not old.get("fund_approx") and item.get("fund_approx"):
            fund_val = old["fund"]
            stock_val = round(item["stock"])
            by_date[dt] = {
                "date": dt,
                "stock": stock_val,
                "fund": fund_val,
                "total": stock_val + fund_val,
                "fund_approx": False,
            }
        else:
            stock_val = round(item["stock"])
            fund_val = round(item["fund"])
            by_date[dt] = {
                "date": dt,
                "stock": stock_val,
                "fund": fund_val,
                "total": stock_val + fund_val,
                "fund_approx": bool(item.get("fund_approx", False)),
            }

    merged = sorted(by_date.values(), key=lambda x: x["date"])[-max_days:]
    out = {
        "version": 1,
        "updated_at": datetime.now(TPE).isoformat(timespec="seconds"),
        "days": merged,
    }
    write_json_atomic(HISTORY_FILE, out)
    return out


def _fmt_axis(v: float) -> str:
    """縱軸刻度精簡格式。"""
    if v >= 100_000:
        return f"{v / 10_000:.1f}萬"
    if v >= 10_000:
        return f"{v / 10_000:.2f}萬"
    return f"{round(v):,}"


def _fmt_point(v: int) -> str:
    """資料點上方精簡金額標註。"""
    if v >= 10_000:
        return f"{v / 10_000:.2f}萬"
    return f"{v:,}"


def _build_large_svg(vals: list[int], days_meta: list[dict], *, is_fund: bool = False) -> dict[str, Any]:
    """計算單張大型折線圖（含 3 條水平格線、重點資料點標註與日期橫軸）的 SVG 座標。"""
    w, h = 432, 152
    pad_l, pad_r, pad_t, pad_b = 50, 14, 22, 22
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    vmin, vmax = min(vals), max(vals)
    span = max(vmax - vmin, 500)
    y_min = vmin - span * 0.25
    y_max = vmax + span * 0.28

    n = len(vals)
    dense = n > 10

    def x_of(i: int) -> float:
        if n <= 1:
            return pad_l + plot_w / 2
        return pad_l + plot_w * i / (n - 1)

    def y_of(v: float) -> float:
        return pad_t + plot_h * (1 - (v - y_min) / (y_max - y_min))

    base_y = pad_t + plot_h
    ticks = []
    for frac in (0.0, 0.5, 1.0):
        tv = y_min + (y_max - y_min) * frac
        ty = pad_t + plot_h * (1 - frac)
        ticks.append({
            "y": round(ty, 1),
            "label": _fmt_axis(tv),
            "is_base": frac == 0.0,
        })

    coords = [(x_of(i), y_of(v)) for i, v in enumerate(vals)]
    polyline = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    area = f"{coords[0][0]:.1f},{base_y:.1f} {polyline} {coords[-1][0]:.1f},{base_y:.1f}"

    max_idx = vals.index(vmax)
    min_idx = vals.index(vmin)
    last_idx = n - 1
    last_x, last_y = coords[last_idx]

    dots = []
    for i, (x, y) in enumerate(coords):
        is_last = (i == last_idx)
        is_max = (i == max_idx)
        is_min = (i == min_idx)
        is_approx = bool(is_fund and days_meta[i].get("fund_approx"))
        show_dot = (not dense) or is_last or is_max or is_min or is_approx

        label = ""
        label_y = round(y - 10, 1)
        label_x = round(x, 1)
        anchor = "middle"

        want_label = is_last or is_max or is_min
        # 避免極值標註與最後一點標註在水平與垂直上重疊
        if want_label and not is_last and abs(x - last_x) < 46 and abs(y - last_y) < 22:
            want_label = False

        if want_label:
            label = _fmt_point(vals[i])
            if is_min and not is_last:
                label_y = round(min(y + 16, base_y - 2), 1)
            elif is_last and is_min:
                label_y = round(min(y + 17, base_y - 2), 1)
            else:
                label_y = round(max(y - 11, 13.0), 1)

            if is_last or x > w - pad_r - 36:
                anchor = "end"
                label_x = round(min(x + 4, w - 2), 1)
            elif i == 0 or x < pad_l + 32:
                anchor = "start"
                label_x = round(max(x - 2, pad_l + 2), 1)

        if show_dot or label:
            dots.append({
                "x": round(x, 1),
                "y": round(y, 1),
                "is_last": is_last,
                "is_approx": is_approx,
                "show_dot": show_dot,
                "label": label,
                "label_x": label_x,
                "label_y": label_y,
                "anchor": anchor,
            })

    # 橫軸日期：點數多時均勻取 5 個刻度（必含頭尾），避免文字重疊
    if n <= 8:
        label_indices = list(range(n))
    else:
        label_indices = sorted({round(k * (n - 1) / 4) for k in range(5)})

    xlabels = []
    for i in label_indices:
        dt = days_meta[i]["date"]
        anchor = "middle"
        lx = round(x_of(i), 1)
        if i == 0:
            anchor = "start"
        elif i == last_idx:
            anchor = "end"
        xlabels.append({
            "x": lx,
            "anchor": anchor,
            "label": f"{dt[5:7]}/{dt[8:10]}",
            "is_last": i == last_idx,
        })

    return {
        "w": w,
        "h": h,
        "pad_l": pad_l,
        "x2": w - pad_r,
        "base_y": base_y,
        "stroke_w": 2.6 if dense else 3.0,
        "ticks": ticks,
        "polyline": polyline,
        "area": area,
        "dots": dots,
        "xlabels": xlabels,
    }


def build_view(history: dict | None = None, days: int = DEFAULT_DAYS) -> dict | None:
    """把歷史序列轉成三張輪播卡片（總額／台股／基金）的 view-model。"""
    data = history if isinstance(history, dict) and history.get("days") else load()
    pts = (data.get("days") or [])[-days:]
    if not pts:
        return None

    latest_date = pts[-1]["date"]
    date_label = f"{latest_date[5:7]}/{latest_date[8:10]}"
    period_label = "近1月" if len(pts) >= 15 else f"{len(pts)}日"

    spec = [
        ("cardAssetTotal", "total", "總額走勢", "trend", False),
        ("cardAssetStock", "stock", "台股走勢", "trend", False),
        ("cardAssetFund", "fund", "基金走勢", "fund", True),
    ]
    cards = []
    for dom_id, key, title, icon, is_fund in spec:
        vals = [round(p.get(key, 0)) for p in pts]
        cur = vals[-1]
        prev = vals[-2] if len(vals) >= 2 else cur
        first = vals[0]
        day_diff = cur - prev
        day_pct = (day_diff / prev * 100) if prev else 0.0
        pd_diff = cur - first
        pd_pct = (pd_diff / first * 100) if first else 0.0

        arrow = "▲" if day_diff > 0 else ("▼" if day_diff < 0 else "—")
        d_sign = "+" if day_diff >= 0 else MINUS
        p_sign = "+" if pd_pct >= 0 else MINUS

        cards.append({
            "id": dom_id,
            "key": key,
            "title": title,
            "icon": icon,
            "value": f"{cur:,}",
            "day_change": f"{arrow} {d_sign}{abs(day_diff):,} ({d_sign}{abs(day_pct):.2f}%)",
            "week_change": f"{period_label} {p_sign}{abs(pd_pct):.1f}%",
            "svg": _build_large_svg(vals, pts, is_fund=is_fund),
        })

    return {
        "date_label": date_label,
        "cards": cards,
        "days_count": len(pts),
    }
