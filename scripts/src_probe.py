"""일회성: 여러 속보 출처의 '글 시각 -> 실제로 받아볼 수 있는 시각' 지연을 동시에 잰다. 발송 없음."""
import datetime as D, email.utils, gzip, html, json, re, sys, threading, time, urllib.parse, urllib.request
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
END = time.time() + int(sys.argv[1])
SEEN, ERR, LOCK = {}, {}, threading.Lock()


def get(u, h={}):
    r = urllib.request.urlopen(urllib.request.Request(u, headers=dict({"User-Agent": UA, "Accept-Encoding": "gzip"}, **h)), timeout=12)
    b = r.read()
    return (gzip.decompress(b) if r.headers.get("Content-Encoding") == "gzip" else b).decode("utf-8", "replace")


strip = lambda s: " ".join(html.unescape(re.sub(r"<!\[CDATA\[|\]\]>|<[^>]+>", " ", s or "")).split())
iso = lambda s: D.datetime.fromisoformat(s).timestamp()


def jin10():
    t = get("https://www.jin10.com/flash_newest.js?t=%d" % (time.time() * 1000), {"Referer": "https://www.jin10.com/"})
    for i in json.loads(t[t.index("["):t.rindex("]") + 1]):
        x = i["data"]
        s = strip(x.get("content")) or "[DATA] %s %s %s act=%s exp=%s prev=%s" % (x.get("country"), x.get("time_period"), x.get("name"), x.get("actual"), x.get("consensus"), x.get("previous"))
        yield i["id"], iso(i["time"] + "+08:00"), ("*" if i.get("important") else "") + s


def wscn(ch):
    def f():
        d = json.loads(get("https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=%s&accept=live&limit=20" % ch, {"Referer": "https://wallstreetcn.com/"}))
        for i in d["data"]["items"]:
            yield i["id"], float(i["display_time"]), strip(i.get("title") or i.get("content_text"))
    return f


def cls():
    d = json.loads(get("https://www.cls.cn/api/cache?app=CailianpressWeb&name=telegraphList&os=web&rn=20&sv=8.4.6", {"Referer": "https://www.cls.cn/telegraph"}))
    for i in d["data"]["roll_data"]:
        yield i["id"], float(i["ctime"]), strip(i.get("title") or i.get("content"))


def sina():
    d = json.loads(get("https://zhibo.sina.com.cn/api/zhibo/feed?page=1&page_size=20&zhibo_id=152"))
    for i in d["result"]["data"]["feed"]["list"]:
        yield i["id"], iso(i["create_time"] + "+08:00"), strip(i["rich_text"])


def tme(ch):
    def f():
        for b in get("https://t.me/s/" + ch).split("tgme_widget_message_wrap")[1:]:
            p = re.search(r'data-post="[^/]+/(\d+)"', b); d = re.search(r'<time datetime="([^"]+)" class="time"', b)
            x = re.search(r"message_text[^>]*>(.*?)</div>", b, re.S)
            if p and d: yield p.group(1), iso(d.group(1)), strip(x.group(1)) if x else ""
    return f


INFO = [0, ""]
def fj():
    if time.time() - INFO[0] > 900:
        INFO[:] = [time.time(), re.search(r"var\s+info\s*=\s*'([^']+)'", get("https://www.financialjuice.com/home")).group(1)]
    q = lambda s: urllib.parse.quote('"%s"' % s, safe="")
    t = get("https://live.financialjuice.com/FJService.asmx/Startup?info=%s&TimeOffset=0&tabID=0&oldID=0&TickerID=0&FeedCompanyID=0&strSearch=%s&extraNID=0" % (q(INFO[1]), q("")), {"Referer": "https://www.financialjuice.com/"})
    for i in json.loads(html.unescape(re.search(r"<string[^>]*>(.*)</string>", t, re.S).group(1)))["News"]:
        yield i["NewsID"], iso(i["DatePublished"][:19] + "+00:00"), i["Title"]


def rss(u, shift=0):
    def f():
        for i in re.findall(r"<item\b.*?</item>", get(u), re.S):
            d = re.search(r"<pubDate[^>]*>(.*?)</", i, re.S); t = re.search(r"<title[^>]*>(.*?)</title>", i, re.S)
            try: e = email.utils.parsedate_to_datetime(strip(d.group(1))).timestamp() + shift
            except Exception:
                try: e = iso(strip(d.group(1)) + "+09:00")
                except Exception: continue
            yield strip(t.group(1)), e, strip(t.group(1))
    return f


SRC = [("FJ", fj, 2.5), ("Jin10", jin10, 1.5), ("WSCN전체", wscn("global-channel"), 2), ("WSCN중요", wscn("global"), 4), ("CLS", cls, 3), ("Sina", sina, 3),
       ("TG marketfeed", tme("marketfeed"), 5), ("TG jin10data", tme("jin10data"), 10), ("trumpstruth", rss("https://trumpstruth.org/feed"), 30),
       ("인포맥스", rss("https://news.einfomax.co.kr/rss/allArticle.xml"), 20), ("연합최신", rss("https://www.yna.co.kr/rss/news.xml"), 20)]


def loop(name, fn, gap):
    first = True
    while time.time() < END:
        a = time.time()
        try:
            for k, t, s in fn():
                with LOCK:
                    if (name, k) not in SEEN: SEEN[(name, k)] = (None if first else time.time(), t, s[:150])
            first = False
        except Exception as e:
            with LOCK: ERR.setdefault(name, []).append(repr(e)[:70])
        time.sleep(max(0.2, gap - (time.time() - a)))


th = [threading.Thread(target=loop, args=s) for s in SRC]
[t.start() for t in th]; [t.join() for t in th]
print("== 요약: 새 글 수 / 지연 중앙값 / 90% / 최대(초) / 오류")
for name, _, gap in SRC:
    L = sorted(v[0] - v[1] for k, v in SEEN.items() if k[0] == name and v[0])
    e = ERR.get(name, [])
    print("%-14s %3d건  %s  확인간격 %.1f초  오류 %d %s" % (name, len(L), "중앙 %.1f  90%% %.1f  최대 %.1f" % (L[len(L) // 2], L[int(len(L) * .9)], L[-1]) if L else "-", gap, len(e), e[-1] if e else ""))
print("== 원자료"); f = lambda x: D.datetime.fromtimestamp(x, D.timezone.utc).strftime("%H:%M:%S")
for k, v in sorted(((k, v) for k, v in SEEN.items() if v[0]), key=lambda x: x[1][0]):
    print("RAW\t%s\t%s\t%s\t%.1f\t%s" % (k[0], f(v[1]), f(v[0]), v[0] - v[1], v[2]))
