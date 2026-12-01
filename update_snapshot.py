"""每日收市后更新资金流快照 fund_flow_snapshot.json。

为什么需要它：Streamlit Cloud 的共享 IP 被东财限流，云端取不到 akshare
资金流，App 靠仓库里的快照显示真实资金流。快照目前截至 2026-11-24，
不更新就会逐日变旧，潜伏分 / 连续流入天数 / 卖出提示都会停在旧日子。

做法：用 akshare 取个股资金流（东财口径，与生成现有快照同一路数；
2026-11-24 在本机多次实测可用）。直接调东财接口的版本在 21:20 实测
全部被代理拒连，akshare 同一时间仍可用，所以改走 akshare。
用法（用装有 akshare 的 venv 跑）：
    ~/workspace/.venv-akshare/bin/python update_snapshot.py            # 有新收市日才重写
    ~/workspace/.venv-akshare/bin/python update_snapshot.py --dry-run  # 只核对，不写文件

设计成给每日定时任务跑：交易日约 16:30 收市后执行；非交易日无新日期，
脚本自动跳过，不会误写。写完文件后需推上 GitHub，Streamlit Cloud 检测到
push 会自动重新部署，App 资金流即更新。
"""

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SNAPSHOT_PATH = os.path.join(HERE, "fund_flow_snapshot.json")

# 21 只监控池 + Ren 2026-11-27 朝早手动加的 2 只（688825 长鑫科技、688826 频准激光）
# + Ren 的 4 只持仓（与快照现有股票一致；新增池股/持仓请同步加进来）
# + Ren 2026-11-29 想买入的 3 只（688686 奥普特、300394 天孚通信、688596 正帆科技）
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


def market_of(code):
    return "sh" if code.startswith("6") else ("sz" if code.startswith(("0", "3")) else "bj")


def fetch_flow(code):
    """取一只股近约 121 个交易日的资金流，返回当日行列表；失败抛异常。"""
    import akshare as ak
    ff = ak.stock_fund_flow_individual_hist_em(symbol=code, market=market_of(code))
    ff = ff.sort_values("日期")
    return [{"date": str(r["日期"])[:10], "close": float(r["收盘价"]),
             "change_pct": float(r["涨跌幅"]),
             "main_net_inflow": float(r["主力净流入-净额"])}
            for _, r in ff.iterrows()]


def fetch_with_retries(code):
    """取一只股，失败重试 3 次（等 30/60/90 秒，等限流解除）；返回行列表或 None。"""
    for attempt in range(3):
        try:
            return fetch_flow(code)
        except Exception as e:  # noqa: BLE001
            print(f"{code} 第 {attempt + 1} 次取数失败：{type(e).__name__}: {str(e)[:100]}")
            # 东财限流时短睡无用，改长睡等限流解除；反复触发可限 40 分钟以上
            time.sleep(30 * (attempt + 1))
    return None


def main():
    dry_run = "--dry-run" in sys.argv
    with open(SNAPSHOT_PATH, encoding="utf-8") as f:
        old = json.load(f)
    old_as_of = old.get("as_of")
    print(f"现有快照截至：{old_as_of}")

    new_stocks = {}
    failed = []
    for code in CODES:
        rows = fetch_with_retries(code)
        if not rows:
            print(f"{code} 取数失败，稍后补试")
            failed.append(code)
            continue
        new_stocks[code] = rows[-121:]
        print(f"{code} {len(rows)} 行，最新 {rows[-1]['date']} 收 {rows[-1]['close']} "
              f"主力净流入 {rows[-1]['main_net_inflow']:,.0f}")
        # 每只之间停 1 秒（Ren 2026-12-01 要求：频率低，1 秒/次就够）
        time.sleep(1)

    # 补试：限流系间歇性，随机撞一只；等 120 秒让限流解除，只重试失败的股，最多两轮
    for round_no in (1, 2):
        if not failed:
            break
        print(f"补试第 {round_no} 轮：{failed}，先等 120 秒")
        time.sleep(120)
        still_failed = []
        for code in failed:
            rows = fetch_with_retries(code)
            if not rows:
                print(f"{code} 补试失败")
                still_failed.append(code)
                continue
            new_stocks[code] = rows[-121:]
            print(f"{code} 补试成功 {len(rows)} 行，最新 {rows[-1]['date']} 收 "
                  f"{rows[-1]['close']} 主力净流入 {rows[-1]['main_net_inflow']:,.0f}")
            time.sleep(1)
        failed = still_failed

    if failed:
        print(f"失败 {len(failed)} 只：{failed}，不写文件（保留旧快照）")
        return 1
    new_as_of = max(r[-1]["date"] for r in new_stocks.values())
    print(f"最新收市日：{new_as_of}")
    if new_as_of <= (old_as_of or ""):
        print("无新收市日，快照已是最新，不写文件。")
        return 0

    new = {"as_of": new_as_of, "stocks": new_stocks}
    if dry_run:
        print(f"[dry-run] 会更新到 {new_as_of}，未写文件。")
        return 0
    with open(SNAPSHOT_PATH, "w", encoding="utf-8") as f:
        json.dump(new, f, ensure_ascii=False)
    print(f"快照已更新到 {new_as_of}，共 {len(new_stocks)} 只股。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
