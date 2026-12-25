#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""월스트리트견문(华尔街见闻) 속보 -> 텔레그램.

  wscn_relay.py <초>    그 시간만큼 돈다. 끝나면 run.sh 가 새 코드로 다시 띄운다

사이트가 '중요'로 표시한 속보(channel=global)만 받아 회사 소식을 걸러내고 번역해 올린다.
정시 발송(schedule.py)과 급변동 알림(spike.py)도 여기서 같이 돌지만 스레드가 따로라, 그쪽이
느리거나 고장 나도 속보는 계속 나간다.
"""
import html
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import botlib
import channel
from botlib import STATE_DIR
from channel import kst, log

URL = "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global&accept=live&limit=20"
HEADERS = {"Accept": "application/json, text/plain, */*",
           "Referer": "https://wallstreetcn.com/live/global",
           "Origin": "https://wallstreetcn.com",
           "Accept-Encoding": "identity"}       # 압축해서 받으면 ETag 를 안 준다

POLL_SECONDS = 1.0
STALL_SECONDS = 1.2         # 이만큼 답이 없으면 한 번 더 묻는다. 요청의 2%가 1.5~9초씩 멎는데, 그때
                            # 새로 물으면 0.5초 만에 온다(2026-12 러너 실측)
MAX_AGE_SECONDS = 1800      # 이보다 묵은 속보는 안 보낸다(오래 멎었다 돌아왔을 때 쏟아지지 않게)
RETRY_SECONDS = 30          # 텔레그램이 안 받아 줄 때 다시 보내 보는 간격
REFUSED_SECONDS = 10        # 403·429 를 받으면 쉬는 시간
MAX_REFUSED = 10            # 연달아 이만큼 거절당하면 이 러너의 IP 가 막힌 것이다
NEW_RUNNER = 75             # 이 코드로 끝내면 run.sh 가 다른 러너로 넘긴다
FEED_ALERT_SECONDS = 1800   # 이만큼 계속 못 받으면 채널에 알린다
GAP_ALERT_MINUTES = 30      # 이만큼 멎었다가 다시 시작하면 채널에 알린다
HEARTBEAT_SECONDS = 60

HANDLED_FILE = os.path.join(STATE_DIR, "wscn_sent_titles.json")
HEARTBEAT_FILE = os.path.join(STATE_DIR, "wscn_heartbeat.txt")
FEED_FILE = os.path.join(STATE_DIR, "wscn_feed_down.txt")
LAST_ID_FILE = os.path.join(STATE_DIR, "wscn_last_id.txt")     # 옛 형식. 넘어올 때 한 번만 읽는다


# ---------------------------------------------------------------- 거르기
#
# 원칙: 진짜 뉴스를 버리지 않는다. 애매하면 통과시킨다.

# 회사 공시에서만 쓰이는 표현 -> 무조건 차단
NOISE_STRONG = re.compile(
    r"中签|回购(公司)?股份|股份回购|全资子公司|控股股东|股权激励|"
    r"限售股|解禁|质押|停牌|复牌|定向增发|配股|业绩(预告|快报)|扭亏为盈|"
    r"量化私募|私募.{0,8}(回血|净值|涨超)")
# 거시 뉴스에도 쓰일 수 있는 표현 -> "회사명：" 으로 시작할 때만 차단
NOISE_WEAK = re.compile(
    r"净利润|营业收入|营收|拟投资|拟收购|中标|订单|产能|澄清|传闻|"
    r"价格上调|上调.{0,6}价格|额度|全面升级|重置|用户数|增持|减持|减仓")
# 콜론 앞이 이것들이면 회사가 아니라 인물/기관 -> 차단 대상 아님
NOT_COMPANY = ("特朗普", "拜登", "普京", "报道", "知情人士", "消息人士",
               "分析师", "防长", "外长", "总统", "总理", "部长", "主席",
               "行长", "央行", "美联储", "白宫", "欧盟", "商务部", "外交部",
               "财政部", "国防部", "统计局", "发言人", "国务院", "日本央行",
               "欧洲央行", "传媒", "媒体")
COLON_RE = re.compile(r"^([^\s：:]{2,14})[：:]")

# ── 기업 뉴스 광역 차단 ──
# "회사가 주어인 뉴스"는 종목이 아니라 시장을 보는 용도에 불필요하다.
# 콜론 접두를 곧바로 회사로 간주하면 "伊朗官员：", "北京：", "万斯：" 같은
# 지정학·정책 뉴스가 같이 죽는다(실측 43건 중 6건 오탐). 그래서 접두만으로
# 판단하지 않고, 회사라는 적극적 증거(종목코드 / 회사 접미사)를 요구한다.
TICKER_RE = re.compile(r"[（(]\s*\d{4,6}\.(SH|SZ|BJ|HK)\s*[）)]")
# 주의: 能源·银行 등 일반 업종어가 들어 있어 기관명도 걸린다.
#   예) 美国能源信息署（EIA）：원유 생산량 전망, 中小银行 금리인상
#   운영상 감수하기로 한 오탐이다. 되살리려면 해당 단어를 빼면 된다.
CORP_SFX = re.compile(
    r"集团|股份|控股|有限公司|科技|半导体|电子|汽车|生物|制药|医药|能源|电力|"
    r"地产|置业|航空|重工|钢铁|化工|通信|传媒|证券|保险|基金|银行|资本|实业|"
    r"材料|新材|光电|智能|网络|软件|锂业|矿业|时代|电池|股价")
# 회사명 추출용. 기존 COLON_RE 보다 넓게 잡는다(따옴표·괄호 포함 사명 대응).
COLON_WIDE = re.compile(r"^([^\s：:]{2,24})[：:]")


def noise(t):
    """걸러낼 글이면 이유, 아니면 빈 문자열."""
    if NOISE_STRONG.search(t):
        return "공시"
    m = COLON_RE.match(t)
    if m and not any(x in m.group(1) for x in NOT_COMPANY) and NOISE_WEAK.search(t):
        return "회사 소식"
    if TICKER_RE.search(t):
        return "종목코드"
    m = COLON_WIDE.match(t)
    head = m.group(1) if m else t[:14]
    if not any(x in head for x in NOT_COMPANY) and CORP_SFX.search(head):
        return "회사가 주어"
    return ""


# ---------------------------------------------------------------- 글 다듬기

def headline(item):
    """제목. 비어 있을 때가 많아 그러면 본문 첫 줄을 쓴다."""
    for raw in (item.get("title"), item.get("highlight_title"),
                item.get("content_text") or item.get("content")):
        t = re.sub(r"<br\s*/?>|</p>", "\n", raw or "")
        t = html.unescape(re.sub(r"<[^>]+>", "", t)).strip()
        if t:
            return t.split("\n")[0].strip()[:1200]
    return ""


# 중국 매체가 쓰는 '我国'(우리나라)은 중국이다. 그대로 옮기면 한국 얘기로 읽힌다.
# 다른 나라 사람의 말("伊朗总统：我国…")은 그 나라 얘기라 건드리지 않는다.
FOREIGN_SPEAKER = re.compile(
    r"^[^：:]*(美|俄|日本|韩|朝鲜|英国|法国|德国|欧|伊朗|以色列|以总理|乌|印|加拿大|澳|"
    r"巴西|土耳其|沙特|越南|特朗普|普京|泽连斯基|内塔尼亚胡)[^：:]*[：:]")


def our_country(t):
    return t if FOREIGN_SPEAKER.match(t) else t.replace("我国", "中国")


def translate(t):
    return botlib.to_korean(our_country(t), "Chinese") or t


# ---------------------------------------------------------------- 받아서 보내기

_handled = None         # 처리한 글 기록
_etag = ""              # 지난번에 끝까지 처리한 응답의 표식. 그대로면 서버가 본문 없이 304 만 준다
_latest = 0


def _first_record(items):
    """번호 기록이 없으면(처음이거나 옛 형식에서 넘어온 직후) 지금까지의 글은 처리한 것으로 적는다."""
    try:
        with open(LAST_ID_FILE) as f:
            base = int(f.read())
    except (OSError, ValueError):
        base = max(it["id"] for it in items)
    for it in items:
        if it["id"] <= base:
            _handled.add(it["id"], headline(it)[:120])
    _handled.save()
    log("초기화: %d 번까지는 이미 처리한 것으로 봄" % base)
    for name in ("wscn_last_id.txt", "fomc_last.txt", "polymarket_last.txt"):      # 이제 안 쓰는 파일
        if os.path.exists(os.path.join(STATE_DIR, name)):
            os.remove(os.path.join(STATE_DIR, name))


def poll():
    """새 속보를 한 번 확인해서 보낸다.

    목록은 번호순이 아니라 시각순이고, '중요' 표시가 늦게 붙은 글은 더 큰 번호가 나간 뒤에야
    나타난다. 그래서 번호 크기로 새 글을 가리지 않고 처리한 글의 기록과 대조한다."""
    global _handled, _etag, _latest
    r = botlib.http_request(URL, timeout=5, stall=STALL_SECONDS,
                            headers=dict(HEADERS, **{"If-None-Match": _etag} if _etag else {}))
    if r.status == 304:
        return
    # 옛것부터. 목록에 같은 글이 두 번 들어 있을 때가 있어 번호로 묶는다
    items = list({it["id"]: it for it in r.json()["data"]["items"][::-1] if it.get("type") == "live"}.values())
    if not items:
        raise RuntimeError("응답에 속보가 없음")
    if _handled is None:
        _handled = botlib.Handled(HANDLED_FILE)
    if not _handled.newest():
        _first_record(items)
    _latest = max(it["id"] for it in items)

    batch = {}
    for it in items:
        head = headline(it)
        key = head[:120]
        if _handled.has(it["id"], key) or key in batch:
            continue
        it["at"] = it.get("display_time") or time.time()
        age = time.time() - it["at"]
        why = "빈 글" if not head else "%d분 묵음" % (age / 60) if age > MAX_AGE_SECONDS else noise(head)
        if why:
            log("거름(%s): %s" % (why, head[:50]))
            _handled.add(it["id"], key)
            _handled.save()
        else:
            batch[key] = it, head

    # 번역은 한꺼번에 시작해 두고 보내는 순서만 지킨다. 그동안 텔레그램에 미리 연결해 둔다.
    with ThreadPoolExecutor(4) as pool:
        kos = pool.map(translate, [head for _, head in batch.values()])
        if batch:
            botlib.preconnect(botlib.TELEGRAM_API)
        for (key, (it, head)), ko in zip(batch.items(), kos):
            # 번역문은 본문, 원문과 시간은 인용 블록: "원문 (HH:MM)"
            quote = "(%s)" % kst("%H:%M", it["at"])
            channel.post("%s\n%s" % (ko, quote if ko == head else head + " " + quote), len(ko) + 1)
            _handled.add(it["id"], key)
            _handled.save()
            log("보냄 %d (올라온 지 %d초): %s" % (it["id"], time.time() - it["at"], ko[:50]))
    _etag = r.headers.get("ETag") or ""


# ---------------------------------------------------------------- 장애 알림

def notify(text):
    try:
        channel.post(text)
    except channel.NotDelivered:
        pass                            # 못 알려도 그만이다. 속보가 먼저다


def note_feed(feed, err=None):
    """속보를 계속 못 받으면 채널에 한 번 알리고, 다시 되면 한 번 더 알린다."""
    change = feed.note(err is not None)
    if change:
        what, minutes = change
        notify("✅ 华尔街见闻 속보 수집 복구 (%d분 만에)" % minutes if what == "up" else
               "⚠️ 华尔街见闻 속보 수집 장애 (%s) — %d분째 실패 중" % (str(err)[:100], minutes))


def note_gap():
    """오래 멎었다가 다시 시작했으면 채널에 알린다. 러너 하나가 죽은 정도면 몇 분 안에
    이어받으므로, 여기까지 오는 건 둘 다 죽었거나 깃허브 자체가 멎었을 때다."""
    gap = botlib.minutes_since(HEARTBEAT_FILE)
    if gap >= GAP_ALERT_MINUTES:
        write_heartbeat()               # 먼저 적어야 다시 떠도 또 알리지 않는다
        notify("⚠️ 중국 속보 릴레이가 %d분 동안 멎었다가 다시 시작했습니다." % gap)


def write_heartbeat():
    botlib.atomic_write(HEARTBEAT_FILE, "%s 최신글=%d\n" % (
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), _latest))


# ---------------------------------------------------------------- 실행

# 각 스레드 안에서 불러온다. 거기서 무슨 일이 나도 속보는 계속 나가야 한다.

def _run_schedule():
    import schedule
    schedule.tick()


def _watch_spikes():
    import spike
    spike.tick()


def run_loop(duration):
    """duration 초 동안 돈다. 종료 코드를 돌려준다."""
    stop = threading.Event()
    threads = [botlib.every_second("정시 발송", _run_schedule, stop),
               botlib.every_second("급변동 감시", _watch_spikes, stop)]
    feed = botlib.Outage(FEED_FILE, FEED_ALERT_SECONDS)
    end, beat, refused = time.time() + duration, 0, 0
    note_gap()
    while time.time() < end and refused < MAX_REFUSED:
        started, pause, err = time.time(), 0, None
        try:
            poll()
            refused = 0
        except channel.NotDelivered:
            pause = RETRY_SECONDS
        except Exception as e:
            err, pause = e, POLL_SECONDS * 4
            log("속보 확인 오류: %s" % repr(e)[:200])
            if getattr(e, "code", None) in (403, 429):
                refused, pause = refused + 1, REFUSED_SECONDS
        note_feed(feed, err)
        if time.time() - beat >= HEARTBEAT_SECONDS:
            write_heartbeat()
            beat = time.time()
        time.sleep(max(0.0, started + POLL_SECONDS + pause - time.time()))

    stop.set()
    for t in threads:                   # 보내던 시황은 마저 보내고 끝낸다
        t.join(120)
    write_heartbeat()
    return NEW_RUNNER if refused >= MAX_REFUSED else 0


if __name__ == "__main__":
    os.makedirs(STATE_DIR, exist_ok=True)
    sys.exit(run_loop(int(sys.argv[1])))
