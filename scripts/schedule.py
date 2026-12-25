#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""정해진 시각에 보내는 글: 지역별 시황, 공포·탐욕 지수, FOMC 확률.

  schedule.py fomc|fng|asia|europe|us_am|us    지금 한 번 보낸다(send 워크플로가 쓴다)

깃허브 예약은 한 시간 넘게 밀릴 때가 많아, 늘 떠 있는 속보 릴레이가 매초 tick() 을 부른다.
"""
import json
import os
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import botlib
import fng
import fomc
import market
from channel import log

# 이름, 시간대, 현지 시각, 할 일. 평일만 보낸다. 현지 시각이라 서머타임은 저절로 따라간다.
JOBS = [
    ("아시아 마감 시황", "Asia/Seoul", "17:15", market.send, "asia"),
    ("유럽 마감 시황", "Europe/Berlin", "17:45", market.send, "europe"),
    ("미국 오전 시황", "America/New_York", "10:00", market.send, "us_am"),
    ("공탐 장중", "America/New_York", "13:00", fng.send, "미국장 장중"),
    ("FOMC 폴리마켓", "America/New_York", "16:00", fomc.send),
    ("공탐 마감", "America/New_York", "17:30", fng.send, "미국장 마감"),
    ("미국 마감 시황", "America/New_York", "17:30", market.send, "us"),
]
CATCH_UP = 15           # 제시각에 못 보냈으면 이만큼(분)까지만 늦게라도 보낸다
DONE_FILE = os.path.join(botlib.STATE_DIR, "tick_sent.json")     # {이름: 마지막으로 보낸 날}

_done = None
_retry_at = {}


def tick():
    global _done
    if _done is None:
        _done = botlib.load_json(DONE_FILE)
    for name, zone, at, send, *arg in JOBS:
        now = datetime.now(ZoneInfo(zone))
        late = now.hour * 60 + now.minute - int(at[:2]) * 60 - int(at[3:])
        today = str(now.date())
        if now.weekday() >= 5 or not 0 <= late < CATCH_UP or _done.get(name) == today \
                or time.time() < _retry_at.get(name, 0):
            continue
        log("정시 발송: %s" % name)
        _mark(name, today)              # 먼저 적는다. 보내다 죽어도 두 번 나가지 않게
        try:
            send(*arg)
        except Exception as e:
            log("%s 실패, 1분 뒤에 다시: %s" % (name, repr(e)[:200]))
            _retry_at[name] = time.time() + 60
            _mark(name, "")


def _mark(name, day):
    _done[name] = day
    botlib.atomic_write(DONE_FILE, json.dumps(_done, ensure_ascii=False))


if __name__ == "__main__":
    what = sys.argv[1]
    if what == "fomc":
        fomc.send()
    elif what == "fng":
        fng.send(force=True)
    else:
        market.send(what, force=True)
