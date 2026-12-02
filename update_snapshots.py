"""每日收市后更新两个快照：fund_flow_snapshot.json 与 kline_snapshot.json。

用途：供 GitHub Actions 定时跑（.github/workflows/update-snapshots.yml），
在 GitHub 的机上取东财数据并直接 commit 回仓库。App（Ren 的 Mac 本机）
git pull 之后即见新数，唔使再经 Muse 人手攞数、推 GitHub。

为什么要放 Actions 跑：东财 push2his 按出口 IP 限流，Ren 屋企 IP 同
Muse 的 VM IP 都被限死；GitHub Actions 用 GitHub 的出口 IP（同两者都
唔同），有机会通。跑唔跑得通要实测验证（Actions 页面手动触发一次）。

数据来源（东财 push2his，免费）：
- 资金流：akshare stock_fund_flow_individual_hist_em（底层即 push2his
  /api/qt/stock/fflow/daykline/get），每只取最后 121 行。
- 日 K 线：直接调 push2his /api/qt/stock/kline/get（前复权 fqt=1），
  参数与 data_provider.py 的 fetch_history_em 一致。

用法（GitHub Actions 自动跑；本机测试可用装有 akshare 的 venv）：
    python update_snapshots.py

两个文件各自独立：某只失败只影响该文件，全部成功先写该文件；失败就
唔写该文件、保留旧文件，打印失败清单，脚本返回非零退出码。
非交易日无新收市日时不重写，返回 0。
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
FLOW_PATH = os.path.join(HERE, "fund_flow_snapshot.json")
KLINE_PATH = os.path.join(HERE, "kline_snapshot.json")

# 与 update_snapshot.py 的 CODES 一致（31 只）；新增池股/持仓请同步加进来
CODES = [
    "300604", "688981", "002371", "300750", "600519",
    "000858", "300014", "601318", "002415",
    "688012", "603986", "688008", "002049", "600460",
    "002594", "300274", "601012", "600276", "300015",
    "000333", "600036",
    "688825", "688826", "688418",
    "301568", "688362", "688400", "603203",
    "688686", "300394", "688596",
]

KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"


def market_of(code):
    return "sh" if code.startswith("6") else ("sz" if code.startswith(("0", "3")) else "bj")


def fetch_flow(code):
    """取一只股近约 121 个交易日的资金流，返回当日行列表；失败抛异常。
    与 update_snapshot.py 的 fetch_flow 逻辑一致。"""
    import akshare as ak
    ff = ak.stock_fund_flow_individual_hist_em(symbol=code, market=market_of(code))
    ff = ff.sort_values("日期")
    return [{"date": str(r["日期"])[:10], "close": float(r["收盘价"]),
             "change_pct": float(r["涨跌幅"]),
             "main_net_inflow": float(r["主力净流入-净额"])}
            for _, r in ff.iterrows()]


def fetch_with_retries(code):
    """取一只股资金流，失败重试 3 次（等 30/60/90 秒，等限流解除）；返回行列表或 None。
    与 update_snapshot.py 的 fetch_with_retries 逻辑一致。"""
    for attempt in range(3):
        try:
            return fetch_flow(code)
        except Exception as e:  # noqa: BLE001
            print(f"{code} 资金流第 {attempt + 1} 次取数失败：{type(e).__name__}: {str(e)[:100]}")
            # 东财限流时短睡无用，改长睡等限流解除；反复触发可限 40 分钟以上
            time.sleep(30 * (attempt + 1))
    return None


def fetch_kline(code):
    """取一只股近 120 日的日 K 线（前复权），返回行列表；失败抛异常。
    参数与 data_provider.py 的 fetch_history_em 逐项一致。"""
    import requests
    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=120)).strftime("%Y%m%d")
    secid = ("1." if code.startswith("6") else "0.") + code
    resp = requests.get(
        KLINE_URL,
        params={"secid": secid, "klt": "101", "fqt": "1",
                "beg": start, "end": end,
                "fields1": "f1,f2,f3,f4,f5",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=15,
    )
    payload = resp.json()
    klines = (payload.get("data") or {}).get("klines") or []
    if payload.get("rc") != 0 or not klines:
        raise ValueError(f"东财 K 线无数据 (rc={payload.get('rc')})")
    rows = []
    for k in klines:
        # 顺序：日期,开盘,收盘,最高,最低,成交量,成交额,振幅,涨跌幅,涨跌额,换手率
        p = k.split(",")
        rows.append({
            "日期": p[0],
            "开盘": float(p[1]), "收盘": float(p[2]),
            "最高": float(p[3]), "最低": float(p[4]),
            "成交量": float(p[5]), "成交额": float(p[6]),
            "振幅": float(p[7]), "涨跌幅": float(p[8]),
            "换手率": float(p[10]),
        })
    rows.sort(key=lambda r: r["日期"])
    return rows


def fetch_kline_with_retries(code):
    """取一只股 K 线，失败重试 3 次（等 30/60/90 秒，等限流解除）；返回行列表或 None。"""
    for attempt in range(3):
        try:
            return fetch_kline(code)
        except Exception as e:  # noqa: BLE001
            print(f"{code} K 线第 {attempt + 1} 次取数失败：{type(e).__name__}: {str(e)[:100]}")
            time.sleep(30 * (attempt + 1))
    return None


def _read_old_as_of(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("as_of")
    except Exception:
        return None


def update_fund_flow_snapshot():
    """更新资金流快照；成功或已是最新返回 True，失败返回 False。"""
    old_as_of = _read_old_as_of(FLOW_PATH)
    print(f"现有资金流快照截至：{old_as_of}")

    new_stocks = {}
    failed = []
    for code in CODES:
        rows = fetch_with_retries(code)
        if not rows:
            print(f"{code} 资金流取数失败")
            failed.append(code)
            continue
        new_stocks[code] = rows[-121:]
        print(f"{code} 资金流 {len(rows)} 行，最新 {rows[-1]['date']} 收 {rows[-1]['close']} "
              f"主力净流入 {rows[-1]['main_net_inflow']:,.0f}")
        # 每只之间停 1 秒（低频，防限流）
        time.sleep(1)

    if failed:
        print(f"资金流失败 {len(failed)} 只：{failed}，不写文件（保留旧快照）")
        return False
    new_as_of = max(r[-1]["date"] for r in new_stocks.values())
    print(f"资金流最新收市日：{new_as_of}")
    if new_as_of <= (old_as_of or ""):
        print("资金流无新收市日，快照已是最新，不写文件。")
        return True

    new = {"as_of": new_as_of, "stocks": new_stocks}
    with open(FLOW_PATH, "w", encoding="utf-8") as f:
        json.dump(new, f, ensure_ascii=False)
    print(f"资金流快照已更新到 {new_as_of}，共 {len(new_stocks)} 只股。")
    return True


def update_kline_snapshot():
    """更新 K 线快照；成功或已是最新返回 True，失败返回 False。"""
    old_as_of = _read_old_as_of(KLINE_PATH)
    print(f"现有 K 线快照截至：{old_as_of}")

    new_stocks = {}
    failed = []
    for code in CODES:
        rows = fetch_kline_with_retries(code)
        if not rows:
            print(f"{code} K 线取数失败")
            failed.append(code)
            continue
        new_stocks[code] = rows
        print(f"{code} K 线 {len(rows)} 行，最新 {rows[-1]['日期']} 收 {rows[-1]['收盘']}")
        # 每只之间停 1 秒（低频，防限流）
        time.sleep(1)

    if failed:
        print(f"K 线失败 {len(failed)} 只：{failed}，不写文件（保留旧快照）")
        return False
    new_as_of = max(r[-1]["日期"] for r in new_stocks.values())
    print(f"K 线最新收市日：{new_as_of}")
    if new_as_of <= (old_as_of or ""):
        print("K 线无新收市日，快照已是最新，不写文件。")
        return True

    new = {"as_of": new_as_of, "stocks": new_stocks}
    with open(KLINE_PATH, "w", encoding="utf-8") as f:
        json.dump(new, f, ensure_ascii=False)
    print(f"K 线快照已更新到 {new_as_of}，共 {len(new_stocks)} 只股。")
    return True


def main():
    ok_flow = update_fund_flow_snapshot()
    ok_kline = update_kline_snapshot()
    if ok_flow and ok_kline:
        print("两个快照都已是最新（或已更新）。")
        return 0
    print("快照更新未完成，见上文失败清单。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
