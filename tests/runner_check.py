"""일회성: 실제 러너에서 옛 코드와 새 코드의 속도를 잰다. 채널에 보내지 않는다."""
import json, os, statistics as st, subprocess, sys, tempfile, time, urllib.request
OLD = "529f37855"; R = os.getcwd(); d = tempfile.mkdtemp()
for f in ("wscn_relay", "market", "fng", "fomc", "spike"):
    open("%s/%s.py" % (d, f), "wb").write(subprocess.run(["git", "show", "%s:scripts/%s.py" % (OLD, f)], capture_output=True).stdout)
code = '''
import sys, time, json, statistics as st
ver = sys.argv[1]; sys.path.insert(0, sys.argv[2])
import wscn_relay as w, market, spike
t = []; n = 0
if ver == "old":
    for _ in range(25):
        a = time.time(); w.fetch(20); t.append(time.time() - a); time.sleep(.5)
else:
    tag = ""
    for _ in range(25):
        a = time.time(); r = w.botlib.http_request(w.URL, timeout=5, headers=dict(w.HEADERS, **({"If-None-Match": tag} if tag else {})))
        t.append(time.time() - a); n += len(r.data); tag = r.headers.get("ETag") or tag; time.sleep(.5)
print(ver, "속보 확인 25번: 첫 번 %.2f초, 그 뒤 보통 %.3f초, 느린 것 %.3f초, 받은 본문 %d바이트" % (t[0], st.median(t[1:]), sorted(t[1:])[-2], n))
for r in ("asia", "us"):
    a = time.time(); m = market.render(r); print(ver, r, "시황 만들기 %.1f초" % (time.time() - a)); print("TEXT" + json.dumps([r, m[0]]))
a = time.time()
if ver == "old":
    for s in spike.SYMBOLS: spike.bars(s[0])
    print("old 급변동 여섯 종목 %.2f초" % (time.time() - a))
else:
    x = w.botlib.http_request(spike.URL, timeout=5).json(); print("new 급변동 여섯 종목 %.2f초" % (time.time() - a), {k: len(v["close"]) for k, v in x.items()})
    w.URL = w.URL.replace("limit=20", "limit=8"); w.MAX_AGE_SECONDS = 86400 * 3; w.noise = lambda t: ""
    import botlib; w._handled = botlib.Handled(w.HANDLED_FILE); w._handled.add(1, "")
    a = time.time(); w.poll(); print("new 8건 번역·출력 %.1f초" % (time.time() - a))
'''
texts = {}
for ver, path in (("old", d), ("new", R + "/scripts")):
    s = tempfile.mkdtemp()
    out = subprocess.run([sys.executable, "-c", code, ver, path], cwd=s, capture_output=True, text=True, env=dict(os.environ, STATE_DIR=s, TELEGRAM_BOT_TOKEN="x", TELEGRAM_CHAT_ID="x"))
    for l in out.stdout.splitlines():
        if l.startswith("TEXT"): k, v = json.loads(l[4:]); texts.setdefault(k, []).append(v)
        else: print(l)
    if out.returncode: print(out.stderr[-1500:])
for k, (a, b) in texts.items():
    same = [x for x, y in zip(a.split("\n"), b.split("\n")) if x != y]; print(k, "글 같음" if not same else "다른 줄 %s" % same)
