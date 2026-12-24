# -*- coding: utf-8 -*-
"""종목기본정보(stk/ksq_isu_base_info)를 받아 master.csv에 종목 구분을 붙이고
개별 보통주만 남긴 유니버스(universe.csv)를 만든다.

제외 대상: 우선주, 스팩(SPAC), 리츠, 신주인수권, ETF/ETN(애초에 다른 API),
외국주권/뮤추얼펀드 등 SECUGRP_NM이 '주권'이 아닌 것.
"""
from __future__ import annotations

import argparse
import os
import time

import pandas as pd
import requests

from common import DATA, MASTER_CSV, MIN_MKTCAP, log

BASE = "https://data-dbg.krx.co.kr/svc/apis"
INFO = {"KOSPI": "sto/stk_isu_base_info", "KOSDAQ": "sto/ksq_isu_base_info"}
UNIVERSE_CSV = DATA / "universe.csv"

# 스팩/리츠 등 사업회사가 아닌 종목 이름 패턴
NAME_EXCLUDE = ("스팩", "기업인수목적")


# 마지막으로 성공한 종목기본정보. KRX OPEN API 가 잠깐 깨져도(200 에 빈 본문/HTML,
# 타임아웃) 파이프라인 전체가 멈추지 않도록 이걸로 대신한다 — 2026-12-24 20:10 에
# 바로 그 일로 저녁 갱신이 통째로 중단됐다. 종목 구분·상장일은 하루 사이에 거의
# 안 바뀌므로 직전 값으로 돌려도 대시보드 품질 손실은 신규상장 1~2종목 정도다.
INFO_CACHE = DATA / "isu_base_info_cache.csv"
RETRY_WAITS = (5, 15, 30, 60, 120)        # 합계 약 4분


def _fetch_market(path: str, bas_dd: str, key: str) -> list[dict]:
    last = ""
    for attempt, wait in enumerate((0, *RETRY_WAITS)):
        if wait:
            log(f"    재시도 {attempt}/{len(RETRY_WAITS)} — {wait}초 대기 ({last})")
            time.sleep(wait)
        try:
            r = requests.get(f"{BASE}/{path}", params={"basDd": bas_dd},
                             headers={"AUTH_KEY": key}, timeout=90)
        except requests.RequestException as e:
            last = f"{type(e).__name__}"
            continue
        if r.status_code != 200:
            last = f"HTTP {r.status_code}"
            continue
        try:
            rows = r.json().get("OutBlock_1") or []
        except ValueError:
            last = f"JSON 아님: {r.text[:80]!r}"
            continue
        if not rows:
            last = "빈 응답"
            continue
        return rows
    raise RuntimeError(f"{path} {bas_dd} 재시도 초과 ({last})")


def _from_cache(reason: str) -> pd.DataFrame:
    if not INFO_CACHE.exists():
        raise SystemExit(f"종목기본정보 수집 실패, 대체할 캐시도 없음: {reason}")
    log(f"  ! 종목기본정보 수집 실패 → 직전 캐시로 대체: {reason}")
    try:
        import notify
        notify.send("⚠ 공매도 대시보드: KRX 종목기본정보 API 가 응답하지 않아 "
                    "직전 캐시로 대신 갱신했습니다(신규상장 종목만 누락 가능).\n"
                    f"{reason}", dedupe="isu-info-cache", cooldown_h=20)
    except Exception:
        pass
    return pd.read_csv(INFO_CACHE, dtype=str)


def fetch_info(bas_dd: str) -> pd.DataFrame:
    key = os.environ["KRX_API_KEY"]
    frames = []
    for mkt, path in INFO.items():
        try:
            rows = _fetch_market(path, bas_dd, key)
        except RuntimeError as e:
            return _from_cache(str(e))
        log(f"  {mkt} 종목기본정보 {len(rows)}건")
        frames.append(pd.DataFrame(rows))
    try:
        import notify
        notify.clear("isu-info-cache")
    except Exception:
        pass
    df = pd.concat(frames, ignore_index=True)
    df["code"] = df["ISU_SRT_CD"].astype(str).str.zfill(6)
    return df[["code", "ISU_ABBRV", "MKT_TP_NM", "SECUGRP_NM", "SECT_TP_NM",
               "KIND_STKCERT_TP_NM", "LIST_DD"]].rename(columns={
        "ISU_ABBRV": "abbrv", "MKT_TP_NM": "market_info", "SECUGRP_NM": "secu_group",
        "SECT_TP_NM": "sector_tp", "KIND_STKCERT_TP_NM": "stock_kind",
        "LIST_DD": "list_date"})


def _cap_label(v: float) -> str:
    """1조 미만이면 억 단위로 적는다 (5,000억 같은 기준을 '0조'로 찍지 않도록)."""
    return f"{v/1e12:.0f}조" if v >= 1e12 else f"{v/1e8:,.0f}억"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="기준일 YYYYMMDD (최근 거래일)")
    ap.add_argument("--min-mktcap", type=float, default=MIN_MKTCAP)
    a = ap.parse_args()

    info = fetch_info(a.date)
    info["code"] = info["code"].astype(str).str.zfill(6)
    info.to_csv(INFO_CACHE, index=False, encoding="utf-8-sig")
    master = pd.read_csv(MASTER_CSV, dtype={"code": str})
    master["code"] = master["code"].astype(str).str.zfill(6)
    # 이 스크립트가 붙였던 열이 master.csv에 이미 남아 있으면 merge가 _x/_y로 갈라진다.
    # (krx_open.py를 다시 돌리지 않고 이 단계만 재실행하는 경우)
    dupes = [c for c in info.columns if c != "code" and c in master.columns]
    m = master.drop(columns=dupes).merge(info, on="code", how="left")

    m["is_common"] = (
        (m["secu_group"] == "주권")
        & (m["stock_kind"] == "보통주")
        & ~m["name"].astype(str).str.contains("|".join(NAME_EXCLUDE), na=False)
    )
    m.to_csv(MASTER_CSV, index=False, encoding="utf-8-sig")

    m["mktcap"] = pd.to_numeric(m["mktcap"], errors="coerce")
    uni = m[m["is_common"] & (m["mktcap"] >= a.min_mktcap)].copy()
    uni = uni.sort_values("mktcap", ascending=False).reset_index(drop=True)
    uni.to_csv(UNIVERSE_CSV, index=False, encoding="utf-8-sig")

    log(f"전체 {len(m):,}종목 → 보통주 {int(m['is_common'].sum()):,}종목 "
        f"→ 시총 {_cap_label(a.min_mktcap)} 이상 유니버스 {len(uni):,}종목")
    log(f"  KOSPI {int((uni['market'] == 'KOSPI').sum())} / "
        f"KOSDAQ {int((uni['market'] == 'KOSDAQ').sum())}")
    log(f"저장: {UNIVERSE_CSV}")
    print(uni[["code", "name", "market", "mktcap", "list_shares"]].head(10).to_string(index=False))


if __name__ == "__main__":
    main()
