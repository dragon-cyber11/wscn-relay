# -*- coding: utf-8 -*-
"""폴리마켓이 보는 다음 FOMC 금리 결정 확률. 평일 미국 장 마감 직후 한 번 보낸다.

'fomc' 시리즈에서 아직 안 끝난 "Fed Decision in <월>?" 중 가장 가까운 회의를 고르므로, 회의가
끝나면 저절로 다음 회의로 넘어간다.
"""
import json
from datetime import datetime, timezone

import botlib
import channel
from channel import kst

SERIES = "https://gamma-api.polymarket.com/events?series_id=35&closed=false&limit=50"   # 35 = fomc

# 폴리마켓 이름 -> 표시명. 이 순서(많이 내리는 쪽부터)로 적는다.
OUTCOMES = {
    "50+ bps decrease": "인하 50bp+",
    "25 bps decrease": "인하 25bp",
    "No change": "동결",
    "25 bps increase": "인상 25bp",
    "50+ bps increase": "인상 50bp+",
}
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def next_meeting(events):
    """마감이 안 지난 금리 결정 중 가장 가까운 것."""
    now, found = datetime.now(timezone.utc), []
    for e in events:
        if (e.get("title") or "").startswith("Fed Decision in") and e.get("endDate"):
            end = datetime.fromisoformat(e["endDate"].replace("Z", "+00:00"))
            if end > now:
                found.append((end, e["title"], e))
    if not found:
        raise RuntimeError("폴리마켓에 열린 FOMC 회의가 없음")
    return min(found)[2]


def odds(event):
    """[(표시명, 확률 %, 하루 변화 %p)]"""
    by_name = {m.get("groupItemTitle"): m for m in event.get("markets") or []
               if m.get("active") and not m.get("closed") and m.get("outcomePrices")}
    return [(ko, float(json.loads(by_name[en]["outcomePrices"])[0]) * 100,
             round(float(by_name[en].get("oneDayPriceChange") or 0) * 100, 1))
            for en, ko in OUTCOMES.items() if en in by_name]


def bar(share, n=15):
    k = max(0, min(n, int(round(share * n))))
    return "▓" * k + "░" * (n - k)


def money(v):
    return "$%.1fM" % (v / 1e6) if v >= 1e6 else "$%.0fK" % (v / 1e3)


def render(event):
    rows = odds(event)
    total = sum(p for _, p, _ in rows)       # 합이 딱 100 은 아니라 막대는 비율로 그린다
    month = event["title"].replace("Fed Decision in", "").strip(" ?")
    lines = ["#FOMC 🏦 폴리마켓", "", "[%s 회의 금리 결정]" % (
        "%d월" % (MONTHS.index(month) + 1) if month in MONTHS else month)]
    lines += ["%s %.1f%% %s" % (bar(p / total), p, name) for name, p, _ in rows]
    moves = ["%s %s%+.1f%%p" % (name, "📈" if c > 0 else "📉", c) for name, _, c in rows if c]
    if moves:
        lines.append("24h " + " · ".join(moves))
    return "\n".join(lines + ["", "거래량 %s" % money(float(event.get("volume") or 0)),
                              "기준 %s KST" % kst("%m-%d %H:%M")])


def send():
    channel.post(render(next_meeting(botlib.get(SERIES, timeout=20))))
