# -*- coding: utf-8 -*-
"""'공매도 거래비중' 신호의 주간 성과를 계속 기록한다 (대시보드 '신호 검증' 탭).

2026-12-24 백테스트(2026-05~12, 30주)에서 잔고비율·잔고증감·DTC·대차증감은
예측력이 없었고, 유일하게 걸린 게 이것이었다:

    공매도 거래비중 5일평균(svr5) 상위 20% − 하위 20%  →  다음 5거래일 +1.1%/주
    (IC +0.06, t≈2.1, 모멘텀·규모·잔고 통제 후에도 유지)

신호 16개를 시험해 하나 걸린 거라 우연일 수 있다. 그래서 그 날 이후를
'실전 구간'으로 떼어 따로 쌓는다. 실전 구간 기록은 처음 계산된 값으로 동결해
data/signal_live.csv 에 남긴다 — 나중에 원천 데이터가 정정돼도 과거 성적표가
조용히 바뀌지 않게.

규칙 (백테스트와 동일하게 고정):
  * 대상: 그날 시총 5,000억 이상 개별 보통주
  * 신호: 전일까지의 공매도 거래량 ÷ 거래량, 5일 평균 (T+1 공표를 감안해 하루 늦춤)
  * 리밸런싱: 5거래일마다, 신호 상위 20% 매수 · 하위 20% 매도 가정, 동일가중
  * 성과: 시장(대상 평균) 대비 초과수익, 비용 미반영
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from common import DATA, MIN_MKTCAP, log

LIVE_START = "20261224"       # 이 날짜(포함) 이후 리밸런싱은 사후 검증 구간
LIVE_CSV = DATA / "signal_live.csv"
HOLD = 5
MIN_N = 50


def _load():
    px = pd.read_csv(DATA / "prices.csv", dtype={"date": str, "code": str},
                     usecols=["date", "code", "close", "mktcap"])
    pn = pd.read_csv(DATA / "short_panel.csv", dtype={"date": str, "code": str},
                     usecols=["date", "code", "short_vol", "acc_trdvol"])
    ms = pd.read_csv(DATA / "master.csv", dtype={"code": str})
    common = set(ms.loc[ms.get("is_common", False) == True, "code"].str.zfill(6))  # noqa: E712
    px = px[px["code"].isin(common)]
    return px, pn


def _stats(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    sp = np.array([r["spread"] for r in rows]) / 100
    ic = np.array([r["ic"] for r in rows])
    n = len(rows)
    t = float(ic.mean() / ic.std(ddof=1) * np.sqrt(n)) if n > 2 and ic.std(ddof=1) > 0 else None
    return {"n": n, "spread": round(float(sp.mean() * 100), 3),
            "ic": round(float(ic.mean()), 4), "t": None if t is None else round(t, 2),
            "hit": round(float((sp > 0).mean() * 100), 1),
            "cum": round(float((np.prod(1 + sp) - 1) * 100), 2)}


def build(base: pd.DataFrame | None = None) -> dict:
    px, pn = _load()
    close = px.pivot(index="date", columns="code", values="close").sort_index()
    mcap = px.pivot(index="date", columns="code", values="mktcap").reindex(close.index)
    pn = pn.dropna()
    pn = pn[pn["acc_trdvol"] > 0]
    svr = (pn.assign(v=pn["short_vol"] / pn["acc_trdvol"])
             .pivot(index="date", columns="code", values="v")
             .reindex(index=close.index, columns=close.columns))
    sig = svr.shift(1).rolling(5, min_periods=5).mean()
    fwd = close.shift(-HOLD) / close - 1

    dates = list(close.index)
    ok = [d for d in dates if sig.loc[d].notna().sum() >= MIN_N]
    if not ok:
        return {}
    first = dates.index(ok[0])
    rebal = dates[first::HOLD]

    rows = []
    for d in rebal:
        univ = mcap.loc[d] >= MIN_MKTCAP
        x = pd.DataFrame({"s": sig.loc[d][univ], "f": fwd.loc[d][univ]}).dropna()
        if len(x) < MIN_N:
            continue
        ex = x["f"] - x["f"].mean()
        q = pd.qcut(x["s"].rank(method="first"), 5, labels=False)
        rows.append({"date": d, "n": len(x),
                     "spread": round(float((ex[q == 4].mean() - ex[q == 0].mean()) * 100), 3),
                     "ic": round(float(x["s"].rank().corr(ex.rank())), 4),
                     "top": round(float(ex[q == 4].mean() * 100), 3),
                     "bottom": round(float(ex[q == 0].mean() * 100), 3)})

    # 실전 구간은 처음 계산된 값으로 동결
    frozen = {}
    if LIVE_CSV.exists():
        f = pd.read_csv(LIVE_CSV, dtype={"date": str})
        frozen = {r["date"]: r for r in f.to_dict("records")}
    new = 0
    for r in rows:
        if r["date"] >= LIVE_START:
            if r["date"] in frozen:
                r.update({k: frozen[r["date"]][k] for k in ("n", "spread", "ic", "top", "bottom")})
            else:
                frozen[r["date"]] = dict(r)
                new += 1
        r["live"] = r["date"] >= LIVE_START
    if new:
        pd.DataFrame(sorted(frozen.values(), key=lambda r: r["date"])).to_csv(
            LIVE_CSV, index=False, encoding="utf-8-sig")
        log(f"신호 검증: 실전 구간 {new}주 새로 기록 → {LIVE_CSV.name}")

    ins = [r for r in rows if not r["live"]]
    live = [r for r in rows if r["live"]]

    # 지금 시점 상·하위 20% (대시보드 유니버스 기준, 신호는 같은 정의)
    now = {}
    last = sig.iloc[-1]
    if base is not None and "code" in base:
        cur = last.reindex(base["code"]).dropna()
        if len(cur) >= MIN_N:
            q = pd.qcut(cur.rank(method="first"), 5, labels=False)
            pair = lambda ser: [[c, round(float(v) * 100, 2)] for c, v in ser.items()]
            now = {"date": sig.index[-1],
                   "top": pair(cur[q == 4].sort_values(ascending=False)),
                   "bottom": pair(cur[q == 0].sort_values())}
    pending = [d for d in rebal if d not in {r["date"] for r in rows}]
    log(f"신호 검증: 검증 {len(ins)}주 + 실전 {len(live)}주 (대기 {len(pending)})")
    return {
        "name": "공매도 거래비중(5일) 상위20% − 하위20%",
        "liveStart": LIVE_START, "hold": HOLD,
        "periods": rows, "insample": _stats(ins), "live": _stats(live),
        "nextRebalance": pending[0] if pending else None,
        "now": now,
    }


if __name__ == "__main__":
    import json
    out = build()
    print(json.dumps({k: v for k, v in out.items() if k != "periods"}, ensure_ascii=False, indent=1))
    print(out["periods"][-3:])
