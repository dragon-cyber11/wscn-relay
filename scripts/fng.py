# -*- coding: utf-8 -*-
"""CNN 공포·탐욕 지수. 미국장 장중과 마감 뒤, 하루 두 번 보낸다."""
import time
from datetime import datetime

import botlib
import channel
from channel import kst

URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
HEADERS = {"Referer": "https://edition.cnn.com/", "Accept": "application/json"}

KO = {"extreme fear": "극단적 공포", "fear": "공포", "neutral": "중립",
      "greed": "탐욕", "extreme greed": "극단적 탐욕"}
EMO = {"extreme fear": "😱", "fear": "😨", "neutral": "😐",
       "greed": "🤑", "extreme greed": "🔥"}


def bar(v, n=20):
    """채움 막대. 텔레그램 글꼴은 글자마다 폭이 달라서, 폭이 같은 블록 문자만 이어 붙인다."""
    p = max(1, min(n, int(round(v / 100.0 * n))))
    return "▓" * p + "░" * (n - p)


def render(j, label):
    fg = j["fear_and_greed"]
    s, rating = float(fg["score"]), fg["rating"]
    at = datetime.fromisoformat(fg["timestamp"]).timestamp()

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
        # CNN 은 미국 장중에만 갱신한다. 언제 값인지 늘 적는다
        "기준 %s KST (%.0f시간 전)" % (kst("%m-%d %H:%M", at), (time.time() - at) / 3600),
    ])


def send(label="현재"):
    channel.post(render(botlib.get(URL, headers=HEADERS, timeout=20), label))
