"""테스트용 가짜 서버. 실제 서비스에는 한 번도 접속하지 않는다."""
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("GEMINI_API_KEY", "test-key")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "T")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import botlib


class Fake:
    """routes: {경로 앞부분: 함수(handler, 경로, 본문) -> (상태, 헤더, 본문) 또는 None(응답 없이 끊음)}"""

    def __init__(self):
        self.routes, self.connections, self.hits = {}, 0, []
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                fake.connections += 1

            def log_message(self, *a):
                pass

            def handle_any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.hits.append((self.command, self.path, body, time.time()))
                fn = next((f for p, f in fake.routes.items() if self.path.startswith(p)), None)
                out = fn(self, self.path, body) if fn else (404, {}, b"")
                if out is None:
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                status, headers, data = out
                data = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
            do_GET = do_POST = do_HEAD = handle_any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()

    def count(self, prefix):
        return sum(1 for h in self.hits if h[1].startswith(prefix))


class Telegram:
    """받은 글을 기록하는 가짜 텔레그램. script 에 응답을 넣어 두면 차례로 쓴다."""

    def __init__(self, fake, delay=0.0):
        self.got, self.script, self.delay = [], [], delay
        fake.routes["/botT/sendMessage"] = self.on
        botlib.TELEGRAM_API = fake.url
        botlib.LIMIT = botlib.Limiter(per_min=1000, gap=0)

    def on(self, h, path, body):
        time.sleep(self.delay)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(body.decode()).items()}
        step = self.script.pop(0) if self.script else "ok"
        if step == "drop":                   # 받아 놓고 응답 없이 끊음
            self.got.append(q)
            return None
        if step == "ok":
            self.got.append(q)
            return 200, {}, {"ok": True}
        code, desc, extra = (step + ("", {}))[:3] if isinstance(step, tuple) else (step, "", {})
        return code, {}, {"ok": False, "description": desc, "parameters": extra or {}}

    @property
    def texts(self):
        return [q["text"] for q in self.got]


def gemini(fake, answer=lambda text: "번역:" + text, delay=0.0, models=("models/gemini-3.5-flash-lite",)):
    """가짜 Gemini. answer 가 예외 대신 (상태, 본문)을 돌려주면 그대로 응답한다."""
    def on(h, path, body):
        if path.startswith("/g/models?"):
            return 200, {}, {"models": [{"name": m, "supportedGenerationMethods": ["generateContent"]} for m in models]}
        time.sleep(delay() if callable(delay) else delay)
        turns = json.loads(body)["contents"]
        out = answer(turns[-1]["parts"][0]["text"].split("\n\n")[-1])
        if isinstance(out, tuple):
            return out[0], {}, out[1]
        return 200, {}, {"candidates": [{"content": {"parts": [{"text": out}]}}]}
    fake.routes["/g/"] = on
    botlib.GEMINI_BASE = fake.url + "/g"
    botlib._gem.update(model=None, off_until=0.0, slow=0, slow_at=0.0)
    botlib._WEB_TRANSLATORS = [("web", fake.url + "/web?sl=%s&q=%s", botlib._dict_reply)]
    fake.routes["/web"] = lambda h, p, b: (200, {}, ["구글:" + urllib.parse.parse_qs(p.split("?")[1])["q"][0]])
