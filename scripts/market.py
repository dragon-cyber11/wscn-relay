# -*- coding: utf-8 -*-
"""지역별 시황. 아시아·유럽·미국 장이 끝난 뒤 각각, 미국은 개장 30분 뒤 오전 시황도 보낸다."""
import csv
import io
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import botlib
import channel
from channel import kst, log

# 종목은 (야후 티커, 표시명, 소수 자릿수)
US = [("^GSPC", "S&P500", 2), ("^IXIC", "나스닥", 2), ("^DJI", "다우", 2),
      ("^RUT", "러셀2000", 2), ("^VIX", "VIX", 2)]
REGIONS = {      # 이름 -> (시간대, 제목, 지수)
    "asia": ("Asia/Seoul", "아시아 마감", [
        ("000001.SS", "상하이", 2), ("^TWII", "대만가권", 2), ("^N225", "닛케이", 2),
        ("^KS11", "코스피", 2), ("^KQ11", "코스닥", 2), ("^HSI", "항셍", 2)]),
    "europe": ("Europe/Berlin", "유럽 마감", [
        ("^GDAXI", "독일DAX", 2), ("^STOXX50E", "유로스톡스50", 2), ("^FTSE", "영국FTSE", 2),
        ("^FCHI", "프랑스CAC", 2), ("^IBEX", "스페인IBEX", 2)]),
    "us_am": ("America/New_York", "미국 오전", US),
    "us": ("America/New_York", "미국 마감", US),
}
US_EXTRA = [     # 미국 시황에만 붙는다
    ("원자재", [("CL=F", "WTI", 2), ("BZ=F", "브렌트", 2), ("GC=F", "금", 2),
              ("SI=F", "은", 2), ("HG=F", "구리", 3), ("NG=F", "천연가스", 3)]),
    ("환율", [("DX-Y.NYB", "달러지수", 2), ("KRW=X", "원/달러", 2),
            ("JPY=X", "엔/달러", 2), ("EURUSD=X", "유로/달러", 4)]),
]
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&range=5d"

# 국채 수익률은 재무부 공식 값을 쓴다. 야후에는 2년물이 없고, 대신 쓸 만한 2YY=F 는 거래가 없어
# 며칠씩 같은 값에 머문다. 미국 동부 오후에 갱신되므로 마감 시황에만 붙인다.
TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
            "daily-treasury-rates.csv/%d/all?type=daily_treasury_yield_curve"
            "&field_tdr_date_value=%d&page&_format=csv")
YIELDS = [("2 Yr", "미2년물"), ("10 Yr", "미10년물"), ("30 Yr", "미30년물")]


# ---------------------------------------------------------------- 조회

def prev_close(price, closes):
    """직전 거래일 종가. 일봉의 마지막 값이 오늘 것인지 어제 것인지는 때에 따라 다르므로, 지금
    값과 더 가까우면 오늘 것으로 본다. (응답의 chartPreviousClose 는 5일 전 값이라 못 쓴다)"""
    return closes[-2] if abs(closes[-1] - price) <= abs(closes[-2] - price) else closes[-1]


def _parse(r):
    """야후 응답 -> (지금 값, 직전 거래일 종가, 마지막 체결 시각)"""
    d = r.json()["chart"]["result"][0]
    closes = [c for c in d["indicators"]["quote"][0]["close"] if c is not None]
    price = d["meta"].get("regularMarketPrice") or closes[-1]
    return price, prev_close(price, closes), d["meta"].get("regularMarketTime") or 0


def quote(row):
    """(표시줄, 마지막 체결 시각). 못 받으면 None."""
    sym, name, nd = row
    try:
        price, prev, at = botlib.get(CHART % urllib.parse.quote(sym), _parse)
    except Exception as e:
        log("%s 조회 실패: %s" % (sym, repr(e)[:100]))
        return None
    # 보이는 자릿수로 먼저 반올림한다. 안 그러면 +0.004% 가 "📈0.00%" 가 된다
    return "%s %s  %s" % (name, format(price, ",.%df" % nd), change(round((price / prev - 1) * 100, 2), 2, "%")), at


def yields():
    """국채 수익률 표시줄. 못 받은 것은 None. 연초에는 전년도 파일까지 봐야 이틀 치가 찬다."""
    rows, year = [], int(kst("%Y"))
    for y in (year, year - 1):
        if len(rows) < 2:
            try:
                rows += botlib.get(TREASURY % (y, y), lambda r: list(csv.DictReader(io.StringIO(r.text))), timeout=25)
            except Exception as e:
                log("재무부 %d년 조회 실패: %s" % (y, repr(e)[:100]))
    out = []
    for col, name in YIELDS:
        try:
            v, prev = float(rows[0][col]), float(rows[1][col])
            out.append("%s %.2f%%  %s" % (name, v, change(round((v - prev) * 100, 1), 1, "bp")))
        except (IndexError, KeyError, TypeError, ValueError):
            out.append(None)
    return out


def change(d, nd, unit):
    return "%s%+.*f%s" % ("📈" if d > 0 else "📉", nd, d, unit) if d else "➡️%.*f%s" % (nd, 0, unit)


# ---------------------------------------------------------------- 글

def render(region):
    """(글, 오늘 거래가 있었는지)"""
    zone, title, index = REGIONS[region]
    groups = [("지수", index)] + (US_EXTRA if index is US else [])
    with ThreadPoolExecutor(8) as pool:                  # 한꺼번에 조회한다
        asked = [(name, pool.map(quote, rows)) for name, rows in groups]
        bonds = pool.submit(yields) if region == "us" else None
        groups = [(name, list(got)) for name, got in asked]
        if not any(groups[0][1]):
            raise RuntimeError("%s 지수를 하나도 못 받음" % title)
        today = datetime.now(ZoneInfo(zone)).date()
        traded = any(q and datetime.fromtimestamp(q[1], ZoneInfo(zone)).date() == today for q in groups[0][1])
        groups = [(name, [q and q[0] for q in got]) for name, got in groups]
        if bonds:
            groups.append(("금리", bonds.result()))

    blocks = []
    for name, lines in groups:
        if any(lines):
            blocks.append("\n".join((["[%s]" % name] if index is US else []) + [x for x in lines if x]))
    missing = sum(lines.count(None) for _, lines in groups)
    return "📊 %s 시황 — %s\n\n%s\n기준 %s KST%s" % (
        title, kst("%m-%d"), "\n\n".join(blocks), kst("%H:%M"),
        " · %d개 항목 조회 실패" % missing if missing else ""), traded


def send(region, force=False):
    """오늘 거래가 없었으면(휴장) 건너뛴다. force 면 전날 값이라도 보낸다."""
    text, traded = render(region)
    if traded or force:
        channel.post(text)
    else:
        log("%s: 휴장이라 건너뜀" % REGIONS[region][1])
