"""일회성: FJ 뉴스 확인도 가끔 멎는지. 1초에 한 번, 1.5초 안에 답이 없으면 새 연결로 하나 더 묻는다."""
import http.client, os, sys, threading, time, urllib.parse
sys.path.insert(0, "fj/scripts"); os.environ["STATE_DIR"] = "/tmp"
import botlib, financialjuice_relay as fj
info = fj.get_info(); got = {}
botlib.http_request = lambda url, **k: got.update(url=url) or (_ for _ in ()).throw(SystemExit)
try: fj.fetch_news(info)
except SystemExit: pass
u = urllib.parse.urlsplit(got["url"]); PATH = u.path + "?" + u.query
H = {"User-Agent": botlib.UA, "Accept-Encoding": "gzip", "Referer": "https://www.financialjuice.com/"}
def ask(c, box):
    t = time.time()
    try: c.request("GET", PATH, headers=H); r = c.getresponse(); n = len(r.read()); box.update(s=r.status, t=time.time() - t, close=r.will_close, n=n)
    except Exception as e: box.update(s=repr(e)[:60], t=time.time() - t, close=True)
new = lambda: http.client.HTTPSConnection(u.netloc, timeout=20)
END, conn, ts, stalls, codes, used = time.time() + 240, None, [], 0, {}, 0
while time.time() < END:
    t0 = time.time()
    if conn is None: conn, used = new(), 0
    box = {}; th = threading.Thread(target=ask, args=(conn, box)); th.start(); th.join(1.5); used += 1
    if th.is_alive():
        b2, c2 = {}, new(); ask(c2, b2); c2.close(); th.join(); stalls += 1; box["close"] = True
        print("멎음 %s | 연결 %d번째 | 원래 것 %s %.1f초 | 새 연결 %s %.2f초" % (time.strftime("%H:%M:%S", time.gmtime(t0)), used, box["s"], box["t"], b2["s"], b2["t"]), flush=True)
    else: ts.append(box["t"])
    codes[box["s"]] = codes.get(box["s"], 0) + 1
    if box["close"]: conn.close(); conn = None
    time.sleep(max(0, t0 + 1 - time.time()))
ts.sort(); print("정상 %d번 중앙 %.3f 90%% %.3f 99%% %.3f 최대 %.2f초 | 멎음 %d번 | 응답 %s" % (len(ts), ts[len(ts)//2], ts[int(len(ts)*.9)], ts[int(len(ts)*.99)], ts[-1], stalls, codes))
