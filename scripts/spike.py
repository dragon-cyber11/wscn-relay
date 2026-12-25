# -*- coding: utf-8 -*-
"""급변동 알림: 주요 선물·환율이 15분 사이 극단적으로 움직이면 숫자만 보낸다(해석은 안 붙인다).

기준은 '진짜 극단값'만 잡도록 실측으로 정했다: 2026-09~10 60일치 5분봉에서 15분 등락 상위
0.02% 수준. 90분에 한 번으로 묶으면 60일 동안 모두 4회였다(ES·NQ 09-14, CL 09-18, GC 09-04).
"""
import json
import os
import time
import urllib.parse

import botlib
import channel
from channel import kst, log

# 야후 티커 -> (표시명, 15분 등락 기준 %, 소수 자릿수)
SYMBOLS = {
    "ES=F": ("S&P500 선물", 1.0, 2),
    "NQ=F": ("나스닥100 선물", 1.3, 2),
    "CL=F": ("WTI", 3.5, 2),
    "GC=F": ("금", 1.5, 1),
    "JPY=X": ("엔/달러", 0.6, 2),
    "KRW=X": ("원/달러", 0.7, 1),
}
URL = ("https://query1.finance.yahoo.com/v8/finance/spark?interval=1m&range=1d&symbols="
       + urllib.parse.quote(",".join(SYMBOLS), safe=","))
EVERY = 30              # 확인 간격(초). 여섯 종목을 한 번에 받는다
WINDOW = 15 * 60        # 비교 구간(초)
SLACK = 90              # 기준 봉을 찾을 때 허용 오차(초). 장이 다시 열린 직후는 이걸로 걸러진다
STALE = 180             # 마지막 체결이 이보다 오래되면(휴장) 판정하지 않는다
COOLDOWN = 90 * 60      # 같은 종목을 다시 알리기까지
SENT_FILE = os.path.join(botlib.STATE_DIR, "spike_last.json")     # {티커: 마지막으로 알린 시각}

_sent = None
_next = 0.0


def check(pts, limit, now):
    """[(시각, 값)] 1분봉 -> (등락 %, 15분 전 값, 지금 값) 또는 None.
    잘못 찍힌 값 하나에 울리지 않도록 마지막 두 봉이 같은 쪽으로 기준을 넘어야 한다."""
    if len(pts) < 3 or now - pts[-1][0] > STALE:
        return None
    then = pts[-1][0] - WINDOW
    ref = next((p for t, p in reversed(pts[:-2]) if t <= then and then - t <= SLACK), None)
    if not ref:
        return None
    last, before = [(p / ref - 1) * 100 for _, p in (pts[-1], pts[-2])]
    if min(abs(last), abs(before)) >= limit and (last > 0) == (before > 0):
        return last, ref, pts[-1][1]
    return None


def render(name, change, ref, price, nd):
    return "#급변동 ⚡ %s\n15분 %s%+.2f%% (%s → %s)\n기준 %s KST" % (
        name, "📈" if change > 0 else "📉", change,
        format(ref, ",.%df" % nd), format(price, ",.%df" % nd), kst("%H:%M"))


def tick():
    """매초 불린다. EVERY 초마다 한 번만 확인한다."""
    global _next, _sent
    now = time.time()
    if now < _next:
        return
    _next = now + EVERY
    if _sent is None:
        _sent = botlib.load_json(SENT_FILE)
    data = botlib.http_request(URL, timeout=5).json()
    for sym, (name, limit, nd) in SYMBOLS.items():
        d = data.get(sym) or {}
        pts = [(t, p) for t, p in zip(d.get("timestamp") or [], d.get("close") or []) if p]
        hit = check(pts, limit, now)
        if hit and now - _sent.get(sym, 0) >= COOLDOWN:
            _sent[sym] = now              # 전송이 실패해도 매번 다시 울리지 않게 먼저 적는다
            botlib.atomic_write(SENT_FILE, json.dumps(_sent))
            log("급변동: %s %+.2f%%" % (name, hit[0]))
            channel.post(render(name, *hit, nd))
