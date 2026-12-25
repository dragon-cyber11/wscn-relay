"""WSCN 릴레이 시험. 가짜 속보 서버·텔레그램·Gemini·야후로 돌리고 실제 서비스에는 접속하지 않는다.
두 봇이 함께 쓰는 botlib.py 와 run.sh 의 시험은 market-alert-relay/tests 에 있다."""
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from fakes import Fake, Telegram, botlib, gemini
import channel
import fng
import market
import schedule
import spike
import wscn_relay as w

channel.TOKEN, channel.CHAT_ID = "T", "C"
botlib.log = w.log = schedule.log = spike.log = market.log = fng.log = lambda m: None


def ko(text):
    """가짜 번역: 한자를 아무 한글로 바꾼다(번역문에 한자가 남으면 봇이 다시 시키므로)."""
    return "번역:" + re.sub("[\u4e00-\u9fff]", lambda m: chr(0xAC00 + ord(m[0]) % 11172), text)


class Feed:
    """가짜 속보 서버. 실제처럼 시각순으로 주고, 바뀐 게 없으면 304 를 준다."""

    def __init__(self, f):
        self.items, self.fail, self.statuses, self.stuck = {}, 0, [], 0
        f.routes["/lives"] = self.on
        w.URL = f.url + "/lives"

    def on(self, h, path, body):
        stuck, self.stuck = self.stuck, 0
        time.sleep(stuck)                       # 이 요청 하나만 멎는다
        items = sorted(self.items.values(), key=lambda x: -x["display_time"])[:20]
        data = json.dumps({"code": 20000, "data": {"items": items}}, ensure_ascii=False).encode()
        tag = str(hash(data))
        status = self.fail or (304 if h.headers.get("If-None-Match") == tag else 200)
        self.statuses.append(status)
        return status, {"ETag": tag}, data if status == 200 else b""

    def add(self, nid, text, age=5, **kw):
        self.items[nid] = dict({"id": nid, "type": "live", "title": "", "content_text": text + "\n",
                                "display_time": int(time.time()) - age}, **kw)


class Case(unittest.TestCase):
    def setUp(self):
        self.f = Fake()
        self.tg, self.feed = Telegram(self.f), Feed(self.f)
        gemini(self.f, ko, delay=0.02)
        self.dir = tempfile.mkdtemp()
        for m, names in ((w, ("HANDLED_FILE", "HEARTBEAT_FILE", "FEED_FILE", "LAST_ID_FILE")),
                         (schedule, ("DONE_FILE",)), (spike, ("SENT_FILE",))):
            for n in names:
                setattr(m, n, os.path.join(self.dir, os.path.basename(getattr(m, n))))
        self.restart()

    def restart(self):
        """프로세스가 새로 뜬 것과 같게 — 파일에 남은 것만 이어진다."""
        w._handled, w._etag = None, ""
        schedule._done, schedule._retry_at = None, {}
        spike._sent, spike._next = None, 0.0

    def heads(self):
        return [t.split("\n")[0] for t in self.tg.texts]


class News(Case):
    def setUp(self):
        super().setUp()
        self.feed.add(100, "旧闻", age=600)
        w.poll()                            # 첫 실행: 지금까지의 글은 안 보낸다
        self.assertEqual(self.tg.got, [])

    def test_글_모양(self):
        self.feed.add(101, "我国出口增长5%。")
        self.feed.add(102, "正文", title="<b>美联储</b>维持利率&amp;", age=3)
        w.poll()
        quotes = [t + channel.kst(" (%H:%M)", self.feed.items[i]["display_time"])
                  for i, t in ((101, "我国出口增长5%。"), (102, "美联储维持利率&"))]
        self.assertEqual(self.tg.texts, [ko("中国出口增长5%。") + "\n" + quotes[0],
                                         ko("美联储维持利率&") + "\n" + quotes[1]])
        e = json.loads(self.tg.got[0]["entities"])[0]
        self.assertEqual((e["type"], self.tg.texts[0][e["offset"]:][:e["length"]]), ("blockquote", quotes[0]))

    def test_거르기와_중복(self):
        self.feed.add(101, "某某科技：拟回购公司股份")
        self.feed.add(102, "贵州茅台（600519.SH）公告")
        self.feed.add(103, "很久以前的消息", age=2400)
        self.feed.add(104, "央行：维持利率不变")
        self.feed.add(105, "央行：维持利率不变", age=2)      # 같은 글을 번호만 바꿔 다시 올림
        w.poll()
        self.feed.add(106, "央行：维持利率不变", age=1)
        self.restart()
        w.poll()
        self.assertEqual(self.heads(), [ko("央行：维持利率不变")])

    def test_중요_표시가_늦게_붙은_글(self):
        """목록은 시각순이고, 나중에 중요로 바뀐 글은 이미 나간 글보다 번호가 작다."""
        self.feed.add(110, "后来的消息", age=20)
        w.poll()
        self.feed.add(105, "晚标的重要消息", age=300)
        self.restart()                                      # 그 사이 새로 떠도
        w.poll()
        w.poll()
        self.assertEqual(self.heads(), [ko("后来的消息"), ko("晚标的重要消息")])

    def test_나간_글이_고쳐져도_다시_보내지_않는다(self):
        self.feed.add(101, "特朗普：将加税")
        w.poll()
        self.feed.add(101, "特朗普：将加征关税")
        w.poll()
        self.assertEqual(len(self.tg.got), 1)

    def test_바뀐_게_없으면_본문을_받지_않는다(self):
        for _ in range(5):
            w.poll()
        self.assertEqual(self.feed.statuses, [200] + [304] * 5)

    def test_텔레그램이_안_받으면_그_자리부터_다시(self):
        for i in (1, 2, 3):
            self.feed.add(100 + i, "消息%d" % i, age=10 - i)
        self.tg.script = ["ok", (403, "bot was kicked")]
        with self.assertRaises(channel.NotDelivered):
            w.poll()
        w.poll()                                            # 목록은 그대로지만 304 로 넘어가면 안 된다
        self.assertEqual(self.heads(), [ko("消息1"), ko("消息2"), ko("消息3")])

    def test_거부된_글과_응답_없는_글은_넘어간다(self):
        for i in (1, 2, 3, 4):
            self.feed.add(100 + i, "消息%d" % i, age=10 - i)
        self.tg.script = [(400, "bad"), (400, "message is too long"), "ok", "drop", "ok"]
        w.poll()
        w.poll()
        self.assertEqual(self.heads(), [ko("消息2"), ko("消息3"), ko("消息4")])

    def test_옛_형식에서_넘어와도_겹치거나_빠지지_않는다(self):
        for i in (1, 2, 3):
            self.feed.add(100 + i, "消息%d" % i, age=10 - i)
        botlib.atomic_write(w.LAST_ID_FILE, "102")
        botlib.atomic_write(w.HANDLED_FILE, json.dumps({"消息2": time.time()}))
        self.restart()
        w.poll()
        self.assertEqual(self.heads(), [ko("消息3")])

    def test_목록에_같은_글이_두_번_들어_있어도_한_번만(self):
        self.feed.add(101, "消息")
        self.feed.items["고치기 전"] = dict(self.feed.items[101], title="旧标题")
        w.poll()
        w.poll()
        self.assertEqual(len(self.tg.got), 1)

    def test_요청_하나가_멎으면_바로_다시_묻는다(self):
        self.addCleanup(setattr, w, "STALL_SECONDS", w.STALL_SECONDS)
        w.STALL_SECONDS, self.feed.stuck, t = 0.2, 3, time.time()
        self.feed.add(101, "新消息")
        w.poll()
        self.assertEqual(self.heads(), [ko("新消息")])
        self.assertLess(time.time() - t, 1.5)

    def test_우리나라는_중국이고_남의_나라_말은_그대로(self):
        self.assertEqual(w.our_country("我国外汇储备增加"), "中国外汇储备增加")
        self.assertEqual(w.our_country("伊朗总统：我国不会屈服"), "伊朗总统：我国不会屈服")


class Loop(Case):
    def setUp(self):
        super().setUp()
        self.old = {n: getattr(w, n) for n in ("POLL_SECONDS", "REFUSED_SECONDS", "_run_schedule", "_watch_spikes")}
        w.POLL_SECONDS, w.REFUSED_SECONDS = 0.05, 0.01
        w._run_schedule = w._watch_spikes = lambda: None
        self.feed.add(100, "旧闻", age=600)

    def tearDown(self):
        for n, v in self.old.items():
            setattr(w, n, v)

    def test_이_러너의_IP_가_막히면_다른_러너로(self):
        self.feed.fail = 403
        self.assertEqual(w.run_loop(30), w.NEW_RUNNER)
        self.feed.fail = 0
        self.assertEqual(w.run_loop(0.3), 0)

    def test_오래_못_받으면_한_번만_알리고_풀리면_알린다(self):
        self.feed.fail = 500
        for ago in (0, 1000, 1900, 2500):
            botlib.atomic_write(w.FEED_FILE, json.dumps(dict(
                botlib.load_json(w.FEED_FILE), since=time.time() - ago)))
            w.run_loop(0.2)
        self.assertEqual([h[:25] for h in self.heads()], ["⚠️ 华尔街见闻 속보 수집 장애 (HTTP E"])
        self.feed.fail = 0
        w.run_loop(0.2)
        self.assertEqual(self.heads()[1:], ["✅ 华尔街见闻 속보 수집 복구 (41분 만에)"])

    def test_오래_멎었다가_돌아오면_한_번_알린다(self):
        w.run_loop(0.2)
        self.assertEqual(self.tg.got, [])
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3000))
        botlib.atomic_write(w.HEARTBEAT_FILE, old + " 최신글=1\n")
        w.run_loop(0.2)
        w.run_loop(0.2)
        self.assertEqual(self.heads(), ["⚠️ 중국 속보 릴레이가 50분 동안 멎었다가 다시 시작했습니다."])


class Clock(datetime.datetime):
    at = None

    @classmethod
    def now(cls, tz=None):
        return datetime.datetime.fromtimestamp(cls.at, tz)


def utc(text):
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=datetime.timezone.utc).timestamp()


class Schedule(Case):
    def setUp(self):
        super().setUp()
        self.sent, self.jobs, self.fail = [], schedule.JOBS, 0
        schedule.JOBS = [(*j[:3], lambda *a, n=j[0]: self.send(n)) for j in schedule.JOBS]
        schedule.datetime, schedule.time = Clock, self
        self.time = lambda: Clock.at

    def tearDown(self):
        schedule.JOBS, schedule.datetime, schedule.time = self.jobs, datetime.datetime, time

    def send(self, name):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("안 받아짐")
        self.sent.append(name)

    def run_day(self, day, step=1):
        """하루를 분 단위로 흘려 보내고 [(UTC 시각, 이름)]"""
        out = []
        for m in range(0, 1440, step):
            Clock.at = utc(day + " 00:00") + m * 60
            schedule.tick()
            out += [("%02d:%02d" % divmod(m, 60), n) for n in self.sent]
            self.sent.clear()
        return out

    def test_겨울과_여름의_발송_시각(self):
        names = [j[0] for j in self.jobs]
        order = ["아시아 마감 시황", "미국 오전 시황", "유럽 마감 시황", "공탐 장중", "FOMC 폴리마켓", "공탐 마감", "미국 마감 시황"]
        self.assertEqual(sorted(order), sorted(names))
        self.assertEqual(self.run_day("2026-12-22"), list(zip(
            ["08:15", "15:00", "16:45", "18:00", "21:00", "22:30", "22:30"], order)))
        self.assertEqual(self.run_day("2026-07-07"), list(zip(
            ["08:15", "14:00", "15:45", "17:00", "20:00", "21:30", "21:30"], order)))
        self.assertEqual(self.run_day("2026-12-26"), [])            # 토요일

    def test_재시작해도_한_번만_늦으면_안_보낸다(self):
        Clock.at = utc("2026-12-22 08:20")
        schedule.tick()
        self.restart()
        schedule.tick()
        self.assertEqual(self.sent, ["아시아 마감 시황"])
        Clock.at = utc("2026-12-22 15:16")
        schedule.tick()
        self.assertEqual(len(self.sent), 1)

    def test_실패하면_1분_뒤에_다시(self):
        self.fail = 3
        self.assertEqual(self.run_day("2026-12-22")[0], ("08:18", "아시아 마감 시황"))


class Market(Case):
    def yahoo(self, traded_at):
        def on(h, path, body):
            return 200, {}, {"chart": {"result": [{
                "meta": {"regularMarketPrice": 110, "regularMarketTime": traded_at},
                "indicators": {"quote": [{"close": [90, 100, 110]}]}}]}}
        self.f.routes["/chart/"] = on
        self.old, market.CHART = market.CHART, self.f.url + "/chart/%s"
        self.addCleanup(setattr, market, "CHART", self.old)

    def test_휴장이면_건너뛰고_손으로_보내면_보낸다(self):
        self.yahoo(time.time() - 4 * 86400)
        market.send("asia")
        self.assertEqual(self.tg.got, [])
        market.send("asia", force=True)
        self.assertIn("코스피 110.00  📈+10.00%", self.tg.texts[0])

    def test_거래가_있었으면_보낸다(self):
        self.yahoo(time.time())
        market.send("europe")
        self.assertEqual(self.tg.texts[0].count("📈+10.00%"), 5)


class Fng(Case):
    def test_휴장이면_건너뛰고_손으로_보내면_보낸다(self):
        self.addCleanup(setattr, fng, "URL", fng.URL)
        fng.URL, now = self.f.url + "/cnn", datetime.datetime.now(datetime.timezone.utc)
        for hours, force, count in ((0.5, False, 1), (16, False, 1), (16, True, 2)):
            self.f.routes["/cnn"] = lambda h, p, b: (200, {}, {"fear_and_greed": {
                "score": 15.2, "rating": "extreme fear", "timestamp": (now - datetime.timedelta(hours=hours)).isoformat(),
                "previous_close": 11, "previous_1_week": 15.2, "previous_1_month": 40, "previous_1_year": 60}})
            fng.send("미국장 장중", force)
            self.assertEqual(len(self.tg.got), count)
        self.assertIn("15 · 극단적 공포\n공포 ▓▓▓░░░░░░░░░░░░░░░░░ 탐욕\n\n하루전 11  ▲4.2\n일주전 15  ―", self.tg.texts[0])
        self.assertIn("(16시간 전)", self.tg.texts[1])


class Spike(Case):
    def test_극단적일_때_90분에_한_번(self):
        now = time.time()
        t = [int(now) - 60 * i for i in range(20, -1, -1)]
        prices = [100.0] * 19 + [101.2, 101.3]                      # 15분 새 +1.3%
        self.f.routes["/spark"] = lambda h, p, b: (200, {}, {
            "ES=F": {"timestamp": t, "close": prices}, "NQ=F": {"timestamp": t, "close": prices[:-1] + [100]},
            "GC=F": {"timestamp": [x - 900 for x in t], "close": prices}, "CL=F": None})
        self.addCleanup(setattr, spike, "URL", spike.URL)
        spike.URL = self.f.url + "/spark"
        spike.tick()
        spike.tick()
        self.assertEqual(self.f.count("/spark"), 1)                 # 30초에 한 번만 조회한다
        self.restart()
        spike.tick()
        self.assertEqual([x.split("\n")[:2] for x in self.tg.texts],
                         [["#급변동 ⚡ S&P500 선물", "15분 📈+1.30% (100.00 → 101.30)"]])


class Process(Case):
    def test_정시_발송과_급변동이_고장나도_속보는_나간다(self):
        self.feed.add(100, "旧闻", age=600)
        self.feed.add(101, "新消息")
        botlib.atomic_write(os.path.join(self.dir, "wscn_last_id.txt"), "100")
        code = textwrap.dedent("""
            import sys, runpy
            sys.path.insert(0, %r)
            sys.modules["schedule"] = None              # 불러오기부터 실패
            import botlib, channel, spike, wscn_relay
            spike.tick = lambda: 1 / 0
            wscn_relay.URL, botlib.TELEGRAM_API = %r, %r
            botlib.GEMINI_BASE = %r
            sys.exit(wscn_relay.run_loop(3))
        """) % (os.path.dirname(w.__file__), w.URL, self.f.url, self.f.url + "/g")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30,
                             env=dict(os.environ, STATE_DIR=self.dir, TELEGRAM_CHAT_ID="C"))
        self.assertEqual((out.returncode, self.heads()), (0, [ko("新消息")]), out.stdout + out.stderr)
        self.assertIn("정시 발송 오류", out.stdout)
        self.assertIn("급변동 감시 오류", out.stdout)


if __name__ == "__main__":
    unittest.main()
