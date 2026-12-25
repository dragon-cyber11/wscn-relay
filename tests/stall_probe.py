"""일회성: WSCN 응답이 가끔 멎는 원인. 이어 쓰는 연결 / 매번 새 연결을 같은 러너에서 나란히 잰다.
1.5초 안에 답이 없으면 그 순간 새 연결로 하나 더 물어보고, 원래 것이 언제 오는지도 끝까지 본다."""
import http.client, threading, time, collections
HOST, PATH = "api-one-wscn.awtmt.com", "/apiv1/content/lives?channel=global&accept=live&limit=20"
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
     "Accept": "application/json, text/plain, */*", "Referer": "https://wallstreetcn.com/live/global", "Origin": "https://wallstreetcn.com", "Accept-Encoding": "identity"}
END, lock, etag = time.time() + 300, threading.Lock(), [""]
def ask(conn, box):
    t = time.time()
    try:
        conn.request("GET", PATH, headers=dict(H, **({"If-None-Match": etag[0]} if etag[0] else {})))
        r = conn.getresponse(); r.read(); etag[0] = r.headers.get("ETag") or etag[0]
        box.update(s=r.status, t=time.time() - t, close=r.will_close)
    except Exception as e: box.update(s=repr(e)[:60], t=time.time() - t, close=True)
def new(): return http.client.HTTPSConnection(HOST, timeout=12)
def arm(name, keep):
    ts, stalls, conn, used, born = [], [], None, 0, 0
    while time.time() < END:
        t0 = time.time()
        if conn is None: conn, used, born = new(), 0, t0
        box = {}; th = threading.Thread(target=ask, args=(conn, box)); th.start(); th.join(1.5); used += 1
        if th.is_alive():
            b2, c2 = {}, new(); ask(c2, b2); c2.close(); th.join()
            with lock: print("%s 멎음 %s | 연결 %d번째 요청, 나이 %.0f초 | 원래 것: %s %.1f초 | 그때 새 연결: %s %.2f초" % (name, time.strftime("%H:%M:%S", time.gmtime(t0)), used, t0 - born, box["s"], box["t"], b2["s"], b2["t"]), flush=True)
            stalls.append(box["t"]); box["close"] = True
        else: ts.append(box["t"])
        if box["close"] or not keep: conn.close(); conn = None
        time.sleep(max(0, t0 + 1 - time.time()))
    ts.sort(); print("%s: 정상 %d번 중앙 %.3f초 90%% %.3f초 99%% %.3f초 최대 %.2f초 | 멎음 %d번" % (name, len(ts), ts[len(ts)//2], ts[int(len(ts)*.9)], ts[int(len(ts)*.99)], ts[-1], len(stalls)), flush=True)
A = [threading.Thread(target=arm, args=a) for a in (("이어쓰기", True), ("매번새로", False))]
[a.start() for a in A]; [a.join() for a in A]
