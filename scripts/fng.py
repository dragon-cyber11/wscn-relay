# -*- coding: utf-8 -*-
"""CNN 공포·탐욕 지수. 미국장 장중과 마감 뒤, 하루 두 번 보낸다."""
import time
from datetime import datetime

import botlib
import channel
from channel import kst, log

URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
CLOSED_HOURS = 6        # 장이 열리는 날은 늘 1시간 안의 값이다. 이보다 오래됐으면 휴장이다
HEADERS = {"Referer": "https://edition.cnn.com/", "Accept": "application/json"}

KO = {"extreme fear": "극단적 공포", "fear": "공포", "neutral": "중립",
      "greed": "탐욕", "extreme greed": "극단적 탐욕"}
EMO = {"extreme fear": "😱", "fear": "😨", "neutral": "😐",
       "greed": "🤑", "extreme greed": "🔥"}


def bar(v, n=20):
    """채움 막대. 텔레그램 글꼴은 글자마다 폭이 달라서, 폭이 같은 블록 문자만 이어 붙인다."""
    p = max(1, min(n, int(round(v / 100.0 * n))))
    return "▓" * p + "░" * (n - p)


def hours_old(j):
    return (time.time() - datetime.fromisoformat(j["fear_and_greed"]["timestamp"]).timestamp()) / 3600


def render(j, label):
    fg, age = j["fear_and_greed"], hours_old(j)
    s, rating = float(fg["score"]), fg["rating"]

    def change(name, v):
        d = s - float(v)
        mark = "▲%.1f" % d if d > 0 else "▼%.1f" % abs(d) if d < 0 else "―"
        return "%s %.0f  %s" % (name, float(v), mark)

    return "\n".join([
        "%s CNN 공포·탐욕 지수 — %s" % (EMO.get(rating, "📊"), label),
        "",
        "%.0f · %s" % (s, KO.get(rating, rating)),
        "공포 %s 탐욕" % bar(s),
        "",
        # 이름이 모두 세 글자라 뒤따르는 숫자가 같은 자리에서 시작한다
        change("하루전", fg["previous_close"]),
        change("일주전", fg["previous_1_week"]),
        change("한달전", fg["previous_1_month"]),
        change("일년전", fg["previous_1_year"]),
        "",
        "기준 %s KST (%.0f시간 전)" % (kst("%m-%d %H:%M", time.time() - age * 3600), age),
    ])


def send(label="현재", force=False):
    """미국장이 쉬는 날은 값이 그대로라 건너뛴다. force 면 그래도 보낸다."""
    j = botlib.get(URL, headers=HEADERS, timeout=20)
    if force or hours_old(j) < CLOSED_HOURS:
        channel.post(render(j, label))
    else:
        log("공탐: 휴장이라 건너뜀")
