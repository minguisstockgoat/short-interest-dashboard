# -*- coding: utf-8 -*-
"""스퀴즈 레이더 신규 진입 알림 (텔레그램).

레이더 = (바이오·헬스케어 또는 급등락 종목) 중 스퀴즈 압력 상위권.
같은 종목을 매일 다시 알리면 소음이라, 공매도 확정일이 바뀐(=새 잔고가 들어온)
회차에서 '어제 레이더에 없던' 종목만 보낸다. 하루 2~3번 도는 파이프라인이
같은 확정일로 다시 돌면 아무것도 안 보낸다.
"""
from __future__ import annotations

import json

import pandas as pd

from common import DATA, log

STATE = DATA / "radar_state.json"
SCORE_MIN = 80          # 스퀴즈 압력(0~100) 이 이상이면 레이더 진입
RATIO_MIN = 2.0         # 유동주식 대비 잔고가 이보다 작으면 스퀴즈 얘기할 거리가 없다
URL = "https://minguisstockgoat.github.io/short-interest-dashboard/"


def radar(base: pd.DataFrame) -> pd.DataFrame:
    if "squeeze" not in base:
        return base.iloc[0:0]
    m = (base["is_bio"] | base["is_mover"]) & (base["squeeze"] >= SCORE_MIN) \
        & (base["ratio_float"] >= RATIO_MIN)
    return base[m].sort_values("squeeze", ascending=False)


def _line(r) -> str:
    tag = "바이오" if r["is_bio"] else "급등락"
    return (f"• {r['name']} ({tag}) 압력 {r['squeeze']:.0f} · 유동대비 {r['ratio_float']:.1f}% "
            f"· DTC {r['dtc']:.1f}일 · 5일 {r['ret5']:+.1f}%")


def check(base: pd.DataFrame, known_date: str | None) -> None:
    if not known_date:
        return
    cur = radar(base)
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    if st.get("known_date") == known_date:
        return                                   # 같은 잔고로 다시 돈 회차
    prev = set(st.get("codes", []))
    new = cur[~cur["code"].isin(prev)]
    STATE.write_text(json.dumps({"known_date": known_date,
                                 "codes": cur["code"].tolist()}, ensure_ascii=False),
                     encoding="utf-8")
    if not prev:                                 # 첫 실행은 기준선만 깐다
        log(f"레이더 기준선 저장: {len(cur)}종목")
        return
    if new.empty:
        log(f"레이더 신규 진입 없음 (현재 {len(cur)}종목)")
        return
    import notify
    kd = f"{known_date[4:6]}/{known_date[6:]}"
    notify.send(f"🎯 스퀴즈 레이더 신규 진입 {len(new)}종목 (잔고 확정 {kd})\n"
                + "\n".join(_line(r) for r in new.to_dict("records")[:10])
                + f"\n\n{URL}")
