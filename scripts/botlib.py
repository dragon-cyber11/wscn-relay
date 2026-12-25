# -*- coding: utf-8 -*-
"""두 봇(wscn-relay, market-alert-relay)이 함께 쓰는 통신·전송·번역 도구.

두 저장소에 같은 파일이 있다. 고치면 다른 쪽에도 그대로 복사한다.
표준 라이브러리만 쓴다.

  http_request()  연결을 재사용하는 요청. 러너 실측(2026-12): 새 연결은 뉴스 확인 0.43초·
                  텔레그램 전송 0.64초, 재사용하면 0.12초·0.16초.
  Handled         이미 처리한 글의 기록.
  Outage          피드가 오래 막혔을 때와 풀렸을 때 한 번씩만 알리기.
  every_second()  뉴스와 따로 매초 도는 일.
  send_message()  텔레그램 전송. 결과를 다섯 가지로 구분해 돌려준다.
  to_korean()     Gemini -> 구글 -> MyMemory 순 번역.
"""
import calendar
import collections
import gzip
import http.client
import io
import json
import os
import re
import select
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def log(msg):
    """각 봇이 자기 로그 함수로 바꿔 끼운다."""
    print(msg, flush=True)


# ---------------------------------------------------------------- HTTP

class NotSent(urllib.error.URLError):
    """요청이 다 나가기 전에 실패했다(DNS·연결 실패). 다시 보내도 중복이 아니다."""


class Response:
    def __init__(self, status, headers, data):
        self.status, self.headers, self.data = status, headers, data

    @property
    def text(self):
        return self.data.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)


MAX_IDLE = 20              # 이보다 오래 논 연결은 서버가 닫았을 수 있어 새로 연다
_idle = {}                 # (방식, 호스트) -> [(연결, 마지막 사용 시각), ...]
_idle_lock = threading.Lock()
_PROXY = bool(urllib.request.getproxies().get("https"))


def _connect(scheme, netloc, timeout):
    cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = cls(netloc, timeout=timeout)
    try:
        conn.connect()
    except Exception as e:
        conn.close()
        raise NotSent(e)
    return conn


def _take(key):
    """놀고 있는 연결 하나를 꺼낸다(스레드끼리 나눠 쓴다). 없으면 None.
    읽을 것이 있는 연결은 서버가 닫았다는 신호라 버린다."""
    while True:
        with _idle_lock:
            conn, last = _idle[key].pop() if _idle.get(key) else (None, 0)
        if conn is None:
            return None
        if time.time() - last <= MAX_IDLE and not select.select([conn.sock], [], [], 0)[0]:
            return conn
        conn.close()


def _give(key, conn):
    """다 쓴 연결을 돌려놓는다. 오래 논 연결은 이때 정리한다."""
    now = time.time()
    with _idle_lock:
        old = _idle.get(key, [])
        _idle[key] = [x for x in old if now - x[1] <= MAX_IDLE] + [(conn, now)]
    for c, last in old:
        if now - last > MAX_IDLE:
            c.close()


def preconnect(url, timeout=10):
    """곧 쓸 연결을 미리 열어 둔다. 텔레그램 새 연결(0.3초)을 번역을 기다리는 동안 끝낸다."""
    u = urllib.parse.urlsplit(url)
    key = (u.scheme, u.netloc)
    if _PROXY and u.scheme == "https":
        return
    try:
        _give(key, _take(key) or _connect(*key, timeout))
    except NotSent:
        pass                   # 실제로 보낼 때 다시 시도한다


def http_request(url, data=None, headers=None, timeout=10, method=None, redirects=4, stall=None):
    """요청 하나. 4xx/5xx 는 urllib 과 똑같이 HTTPError 로 올린다.

    NotSent 는 확실히 안 나간 것, 그 밖의 예외는 나갔는데 응답을 못 받은 것이다.
    조회(GET)만 끊긴 연결에서 한 번 자동으로 다시 한다. POST 는 이미 처리됐을 수
    있어 다시 보내지 않는다(텔레그램 중복 발송 방지).

    stall: 매초 하는 조회용. 이만큼(초) 답이 없으면 기다리지 않고 한 번 더 묻는다."""
    if stall:
        try:
            return http_request(url, data, headers, stall, method, redirects)
        except (TimeoutError, NotSent):
            pass
    method = method or ("POST" if data is not None else "GET")
    hdrs = {"User-Agent": UA, "Accept-Encoding": "gzip"}
    hdrs.update(headers or {})
    u = urllib.parse.urlsplit(url)
    if _PROXY and u.scheme == "https":      # 프록시를 거치는 개발 환경
        return _via_urllib(url, data, hdrs, timeout, method)

    key = (u.scheme, u.netloc)
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    while True:
        conn = _take(key)
        reused = conn is not None
        if not reused:
            conn = _connect(*key, timeout)
        conn.sock.settimeout(timeout)
        try:
            conn.request(method, path, data, hdrs)
        except Exception as e:
            conn.close()
            if reused:
                continue               # 닫힌 연결에 쓰다 실패. 새 연결로 다시
            raise NotSent(e)
        try:
            r = conn.getresponse()
            raw = r.read()
        except Exception as e:
            conn.close()
            if reused and method != "POST" and not isinstance(e, TimeoutError):
                continue
            raise
        break
    if r.will_close:
        conn.close()
    else:
        _give(key, conn)

    loc = r.headers.get("Location")
    if r.status in (301, 302, 303, 307, 308) and loc and method != "POST" and redirects:
        return http_request(urllib.parse.urljoin(url, loc), None, headers, timeout,
                            method, redirects - 1)
    return _finish(url, r.status, r.reason, r.headers, raw)


def _finish(url, status, reason, headers, raw):
    if raw and (headers.get("Content-Encoding") or "").lower() == "gzip":
        raw = gzip.decompress(raw)
    if status >= 400:
        raise urllib.error.HTTPError(url, status, reason, headers, io.BytesIO(raw))
    return Response(status, headers, raw)


def _via_urllib(url, data, hdrs, timeout, method):
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _finish(url, r.status, "", r.headers, r.read())
    except urllib.error.HTTPError as e:     # urllib 은 304(안 바뀜)도 오류로 올린다
        return _finish(url, e.code, e.reason, e.headers, e.read())
    except urllib.error.URLError as e:
        raise NotSent(e.reason)


def get(url, parse=Response.json, headers=None, timeout=15, tries=3, backoff=(1.0, 3.0)):
    """조회해서 parse 한 값. 일시 오류(5xx·429·연결·깨진 응답)는 다시 하고, 요청 자체가 틀린
    4xx 는 바로 올린다."""
    for att in range(tries):
        try:
            return parse(http_request(url, headers=headers, timeout=timeout))
        except Exception as e:
            fatal = isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500 and e.code != 429
            if fatal or att == tries - 1:
                raise
            time.sleep(backoff[min(att, len(backoff) - 1)])


# ---------------------------------------------------------------- 상태 파일
#
# 어디까지 보냈는지를 STATE_DIR 의 작은 파일들에 적는다. run.sh 가 바뀔 때마다 저장소에 올린다
# (이름에 cache 가 든 파일은 빼고).

STATE_DIR = os.environ.get("STATE_DIR", ".state")


def atomic_write(path, text):
    """임시 파일에 다 쓴 뒤 바꿔치기. 도중에 죽어도 반쯤 쓰인 파일이 남지 않는다."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_json(path):
    """JSON 객체. 없거나 깨졌으면 빈 dict."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def minutes_since(path):
    """하트비트 파일 첫 칸의 시각(UTC)부터 지난 분. 없거나 못 읽으면 0."""
    try:
        with open(path, encoding="utf-8") as f:
            at = calendar.timegm(time.strptime(f.read(20), "%Y-%m-%dT%H:%M:%SZ"))
    except (OSError, ValueError):
        return 0
    return int(time.time() - at) // 60


class Handled:
    """이미 처리한 글의 기록. {번호 또는 제목: 처리한 시각}

    '마지막으로 본 번호보다 큰 글'만 새 글로 치면 글이 빠진다. 번호는 글을 쓰기 시작할 때
    붙어서, 나중에 올라온 글의 번호가 더 작을 수 있다. 2026-12-23 미국 GDP 확정치가 그렇게
    빠졌다(파이낸셜주스 이틀에 9건, 월스트리트견문 한 달에 60건)."""

    def __init__(self, path, keep=1000, same_title=24 * 3600):
        self.path, self.keep, self.same_title = path, keep, same_title
        self.at = {k: t for k, t in load_json(path).items() if isinstance(t, (int, float))}

    def newest(self):
        """기록된 가장 큰 번호. 없으면 0."""
        return max((int(k) for k in self.at if k.isdigit()), default=0)

    def has(self, number, title):
        """처리한 번호이거나, 같은 제목을 하루 안에 이미 처리했으면 True."""
        return str(number) in self.at or time.time() - self.at.get(title, 0) < self.same_title

    def add(self, number, title):
        self.at[str(number)] = int(time.time())
        if title:
            self.at[title] = int(time.time())

    def save(self):
        """최근 것 keep 개만 남긴다."""
        self.at = dict(sorted(self.at.items(), key=lambda x: x[1], reverse=True)[:self.keep])
        atomic_write(self.path, json.dumps(self.at, ensure_ascii=False))


class Outage:
    """계속 실패하면 한 번, 그러다 풀리면 한 번 알리게 해 준다. 재시작해도 이어지도록 적어 둔다."""

    def __init__(self, path, after):
        self.path, self.after = path, after      # after 초 넘게 실패하면 알린다
        self.state = load_json(path)             # 비어 있으면 정상

    def note(self, failed):
        """알릴 때면 ("down" 또는 "up", 지난 분), 아니면 None."""
        if not failed and not self.state:
            return None
        now, before = int(time.time()), dict(self.state)
        since, what = self.state.setdefault("since", now), None
        if not failed:
            what, self.state = "up" if before.get("alerted") else None, {}
        elif not before.get("alerted") and now - since >= self.after:
            what, self.state["alerted"] = "down", True
        if self.state != before:
            atomic_write(self.path, json.dumps(self.state))
        return (what, (now - since) // 60) if what else None


# ---------------------------------------------------------------- 따로 도는 일

def every_second(name, step, stop):
    """step() 을 매초 정각에 부르는 스레드. 오류가 나도 계속 돈다.
    정각에 맞추는 이유: 지표는 08:30:00 처럼 딱 떨어지는 시각에 나온다."""
    def run():
        while not stop.is_set():
            pause = 0
            try:
                step()
            except Exception as e:
                log("%s 오류: %s" % (name, repr(e)[:200]))
                pause = 4
            stop.wait(pause + 1.0 - time.time() % 1.0)
    t = threading.Thread(target=run, name=name, daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------- 텔레그램

class Limiter:
    """텔레그램 채널 한도(분당 20건)를 '최근 60초에 보낸 수'로 지킨다.

    예전엔 건마다 3.5초씩 쉬어서, 발표 순간 13건이 몰리면 마지막 글이 58초 뒤에
    나갔다(2026-12-23). 한도 안의 짧은 몰림은 gap 초 간격으로 바로 보내고, 한도에
    닿을 때만 기다린다.

    urgent(지표 속보)는 줄을 서지 않는다. 보통 글은 reserve 자리를 비워 두고, 급한
    글이 기다리고 있으면 비켜 준다."""

    def __init__(self, per_min=18, gap=1.1, reserve=0):
        self.per_min, self.gap, self.reserve = per_min, gap, reserve
        self.sent = collections.deque()
        self.hold_until = 0.0
        self.waiting = 0             # 기다리는 급한 글 수
        self.lock = threading.Lock()

    def wait(self, urgent=False):
        """보낼 차례가 올 때까지 기다렸다가 자리를 차지한다."""
        gap, limit = (min(0.3, self.gap), self.per_min) if urgent else (
            self.gap, self.per_min - self.reserve)
        with self.lock:
            self.waiting += urgent
        while True:
            with self.lock:
                now = time.time()
                while self.sent and now - self.sent[0] >= 60:
                    self.sent.popleft()
                need = self.hold_until - now
                if self.sent:
                    need = max(need, self.sent[-1] + gap - now)
                over = len(self.sent) - limit
                if over >= 0:
                    need = max(need, self.sent[over] + 60 - now)
                if self.waiting and not urgent:
                    need = max(need, 0.1)
                if need <= 0:
                    self.sent.append(now)
                    self.waiting -= urgent
                    return
            time.sleep(need)

    def hold(self, seconds):
        """서버가 429 로 쉬라고 했을 때 모든 전송을 함께 멈춘다."""
        with self.lock:
            self.hold_until = max(self.hold_until, time.time() + seconds)


LIMIT = Limiter()
TELEGRAM_API = "https://api.telegram.org"

# 400 중 '설정이 틀렸다'는 것들. 메시지 탓이 아니므로 뉴스를 버리면 안 된다.
CONFIG_400 = ("chat not found", "not a member", "not enough rights",
              "chat_id is empty", "bot was blocked", "bot was kicked",
              "chat is deactivated", "have no rights", "user is deactivated")


def u16(s):
    """텔레그램 서식 위치 단위(UTF-16 코드 단위)."""
    return len(s.encode("utf-16-le")) // 2


def send_message(token, chat_id, text, quote_from=None, preview=False, urgent=False, tries=3):
    """텔레그램 전송. (결과, 설명) 을 돌려준다.

      ok        보냄
      unknown   요청은 나갔는데 응답이 없음. 이미 갔을 수 있어 절대 다시 보내지 않는다
                (재시도했다가 같은 글이 수십 번 나간 적이 있다)
      message   이 글 자체가 거부됨(400). 다시 보내도 같다
      config    토큰·채널·권한 문제. 고쳐지면 다시 보내야 하므로 글을 버리면 안 된다
      not_sent  확실히 안 갔음(연결 실패·서버 오류·한도). 나중에 다시 보내도 된다

    quote_from 이 있으면 그 글자부터 끝까지를 인용 블록(왼쪽 세로줄)으로 만든다."""
    url = "%s/bot%s/sendMessage" % (TELEGRAM_API, token)
    fields = {"chat_id": chat_id, "text": text}
    if not preview:
        fields["disable_web_page_preview"] = "true"
    if quote_from is not None and 0 < quote_from < len(text):
        fields["entities"] = json.dumps([{
            "type": "blockquote", "offset": u16(text[:quote_from]),
            "length": u16(text[quote_from:])}])
    why = ""
    att = 0
    while att < tries:
        att += 1
        LIMIT.wait(urgent)
        try:
            http_request(url, urllib.parse.urlencode(fields).encode(), timeout=20, headers={
                "Content-Type": "application/x-www-form-urlencoded"})
            return "ok", ""
        except NotSent as e:
            why = "연결 실패: %s" % e.reason
            log("텔레그램 %s (%d/%d)" % (why, att, tries))
            time.sleep(att)
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8", "replace"))
            except Exception:
                body = {}
            desc = str(body.get("description") or "")[:120]
            why = "HTTP %d %s" % (e.code, desc)
            if e.code == 429:
                wait = int((body.get("parameters") or {}).get("retry_after") or 5)
                log("텔레그램 속도 제한 -> %d초 대기" % wait)
                LIMIT.hold(min(wait + 1, 60))
            elif e.code >= 500:
                log("텔레그램 서버 오류 %s" % why)
                time.sleep(2)
            elif e.code == 400 and not any(x in desc.lower() for x in CONFIG_400):
                if "entities" in fields:        # 서식 탓일 수 있다. 서식 없이 한 번 더
                    log("텔레그램 %s -> 서식 빼고 재시도" % why)
                    del fields["entities"]
                    tries += 1
                    continue
                return "message", why
            else:
                return "config", why
        except Exception as e:
            return "unknown", "%s: %s" % (type(e).__name__, e)
    return "not_sent", why


# ---------------------------------------------------------------- 번역: Gemini
#
# 키(GEMINI_API_KEY)가 없으면 구글 번역만 쓴다. 모델 이름은 자주 바뀌므로 박아 두지
# 않고 쓸 수 있는 목록에서 최신 Flash-Lite 를 고른다(GEMINI_MODEL 로 덮어쓰기 가능).

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip()
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_TIMEOUT = 8
GEMINI_PATIENCE = 2.5       # 이 안에 답이 없으면 그 건은 구글과 경쟁시킨다(보통 0.7초)
GEMINI_COOLDOWN = 900       # 한도·키 문제로 거절당한 뒤 쉬는 시간
GEMINI_SLOW_COOLDOWN = 120  # 연달아 느릴 때 쉬는 시간
MODEL_FILE = os.path.join(tempfile.gettempdir(), "gemini_model.json")
MODEL_TTL = 6 * 3600        # 고른 모델을 기억하는 시간. 봇은 10분마다 새로 뜨는데
                            # 그때마다 목록을 받으면 첫 뉴스가 그만큼 늦는다

_gem = {"model": None, "off_until": 0.0, "slow": 0, "slow_at": 0.0}
_model_lock = threading.Lock()
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_PROMPT = (
    "Translate the following %s financial breaking-news headline into "
    "natural Korean, in the terse style of a Korean wire-service headline.\n"
    "Rules:\n"
    "- Write everything in Hangul. Never output Chinese characters (Hanzi/Hanja).\n"
    "- Expand Chinese-character abbreviations into their usual Korean names "
    "(e.g. 沪深 -> 상하이·선전, 美联储 -> 연준).\n"
    "- Keep acronyms written in Latin letters exactly as they are "
    "(OPEC+, ECB, Fed, IMF, AI, ETF); do not spell them out.\n"
    "- Keep numbers, percentages, currencies, units and tickers exactly as in the source.\n"
    "- Use the common Korean spelling for well-known people and institutions.\n"
    "- Translate only what the source says. Never add names, committees, "
    "explanations, quotation marks or details that are not in the source.\n"
    "%s- Output only the Korean translation, nothing else.\n\n%s")
_HANJA_RETRY = ("Your answer contains Chinese characters. Rewrite it in "
                "Hangul only, same meaning. Output only the translation.")
_SAFETY = [{"category": "HARM_CATEGORY_" + c, "threshold": "BLOCK_NONE"} for c in (
    "HARASSMENT", "HATE_SPEECH", "SEXUALLY_EXPLICIT", "DANGEROUS_CONTENT")]


def _gem_api(path, body=None):
    # 키는 URL 이 아니라 헤더로 보낸다. URL 에 넣으면 오류 로그에 찍힐 수 있다.
    return http_request(GEMINI_BASE + path, timeout=GEMINI_TIMEOUT,
                        data=None if body is None else json.dumps(body).encode(),
                        headers={"x-goog-api-key": GEMINI_KEY,
                                 "Content-Type": "application/json"}).json()


def _model_rank(name):
    """Flash-Lite > Flash, 정식 > 미리보기, 그다음 버전 높은 순."""
    v = re.search(r"gemini-(\d+)(?:\.(\d+))?", name)
    return (2 if "flash-lite" in name else 1,
            0 if re.search(r"preview|exp|tts|image|live|audio|thinking", name) else 1,
            (int(v.group(1)), int(v.group(2) or 0)) if v else (0, 0))


def _gem_model():
    with _model_lock:          # 여러 건을 동시에 번역해도 목록은 한 번만 받는다
        return _gem["model"] or _pick_model()


def _pick_model():
    name = GEMINI_MODEL and "models/" + GEMINI_MODEL.replace("models/", "")
    if not name:
        try:
            with open(MODEL_FILE) as f:
                saved = json.load(f)
            if time.time() - saved["at"] < MODEL_TTL:
                name = saved["model"]
        except Exception:
            pass
    if not name:
        found = [m["name"] for m in _gem_api("/models?pageSize=200").get("models", [])
                 if "generateContent" in (m.get("supportedGenerationMethods") or [])
                 and re.search(r"gemini.*flash", m.get("name", ""))]
        if not found:
            raise RuntimeError("쓸 수 있는 flash 모델 없음")
        name = max(found, key=_model_rank)
        log("Gemini 모델 선택: %s" % name)
        try:
            with open(MODEL_FILE, "w") as f:
                json.dump({"model": name, "at": time.time()}, f)
        except OSError:
            pass
    _gem["model"] = name
    return name


def _gem_error_wait(e):
    """Gemini HTTP 오류 -> (쉴 초, 사유). 0 이면 이 문장만의 문제라 쉬지 않는다."""
    try:
        err = json.loads(e.read().decode("utf-8", "replace")).get("error") or {}
    except Exception:
        err = {}
    details = err.get("details") or []
    status = err.get("status") or ""
    why = next((d["reason"] for d in details if d.get("reason")), status) or "?"
    if e.code == 429:       # 무료 한도. 서버가 알려준 재시도 시각이 있으면 그만큼만
        for d in details:
            m = re.match(r"\d+", str(d.get("retryDelay", "")))
            if m:
                return min(max(int(m.group()) + 1, 30), GEMINI_COOLDOWN), why
        return GEMINI_COOLDOWN, why
    if e.code == 404:       # 모델이 내려갔다. 다음엔 목록에서 다시 고른다
        _gem["model"] = None
        try:
            os.remove(MODEL_FILE)
        except OSError:
            pass
        return 60, why
    if e.code in (401, 403) or (
            e.code == 400 and ("API_KEY" in why or status == "FAILED_PRECONDITION")):
        return GEMINI_COOLDOWN, why
    return (60 if e.code >= 500 else 0), why


def gemini(text, lang="English", names=()):
    """성공하면 번역문. 키가 없거나 쉬는 중이거나 실패하면 None.

    names 는 자주 틀리는 이름 [(원문, 한글)]. 글에 나온 것만 지시에 넣는다."""
    if not GEMINI_KEY or not text or time.time() < _gem["off_until"]:
        return None
    rules = "".join("- Translate %s as %s.\n" % n for n in names if n[0] in text)
    turns = [{"role": "user", "parts": [{"text": _PROMPT % (lang, rules, text)}]}]

    def ask():
        d = _gem_api("/%s:generateContent" % _gem_model(), {
            "contents": turns, "safetySettings": _SAFETY,
            "generationConfig": {"temperature": 0, "maxOutputTokens": 1024}})
        parts = ((d.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts).strip()

    try:
        out = ask()
        if _HAN.search(out):     # 한자가 섞이면 한 번만 고쳐 쓰게 한다
            turns += [{"role": "model", "parts": [{"text": out}]},
                      {"role": "user", "parts": [{"text": _HANJA_RETRY}]}]
            out = ask()
        # 번역문 전체를 따옴표로 감쌌을 때만 벗긴다(문장 안 따옴표는 유지)
        if len(out) >= 2 and out[0] in '"“' and out[-1] in '"”' and '"' not in out[1:-1]:
            out = out[1:-1].strip()
        if not out or out == text.strip() or _HAN.search(out):
            return None
        return out
    except urllib.error.HTTPError as e:
        wait, why = _gem_error_wait(e)
        if wait:
            _gem["off_until"] = time.time() + wait
        log("Gemini HTTP %d(%s) -> %s구글 번역으로"
            % (e.code, why, "%d초간 " % wait if wait else "이번 건만 "))
    except Exception as e:
        log("Gemini 실패(%s) -> 구글 번역으로" % type(e).__name__)
    return None


# ---------------------------------------------------------------- 번역: 구글·MyMemory
#
# 구글은 데이터센터 IP 를 가끔 막는데 호스트마다 막히는 게 달라 여러 곳을 돌린다.

def _dict_reply(d):
    """["번역문", ...] 또는 [["번역문", "원문"], ...]"""
    return "".join(x if isinstance(x, str) else (x[0] or "") for x in d or [] if x)


def _gtx_reply(d):
    """[[["번역문", "원문", ...], ...], ...]"""
    return "".join(s[0] for s in d[0] if s and s[0])


def _mymemory_reply(d):
    # 한도를 넘기면 HTTP 200 인데 번역문 자리에 오류 문구를 준다. 상태값으로 거른다.
    return d["responseData"]["translatedText"] if str(d.get("responseStatus")) == "200" else ""


_WEB_TRANSLATORS = [
    ("clients5", "https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=%s&tl=ko&q=%s", _dict_reply),
    ("gtx", "https://translate.googleapis.com/translate_a/single?client=gtx&sl=%s&tl=ko&dt=t&q=%s", _gtx_reply),
    ("google", "https://translate.google.com/translate_a/single?client=gtx&sl=%s&tl=ko&dt=t&q=%s", _gtx_reply),
    ("mymemory", "https://api.mymemory.translated.net/get?langpair=%s|ko&q=%s", _mymemory_reply),
]
_CODE = {"English": "en", "Chinese": "zh-CN"}


def web_translate(text, lang="English", timeout=5):
    q = urllib.parse.quote(text)
    for name, url, parse in _WEB_TRANSLATORS:
        try:
            out = (parse(http_request(url % (_CODE[lang], q), timeout=timeout).json()) or "").strip()
            if out:
                return out
        except Exception as e:
            log("번역 실패(%s): %s" % (name, repr(e)[:80]))
    return None


def to_korean(text, lang="English", names=()):
    """번역문. 전부 실패하면 None(호출자가 원문을 쓴다).

    Gemini 가 GEMINI_PATIENCE 초 안에 답이 없으면 구글도 부르고 먼저 온 쪽을 쓴다.
    예전엔 한 번 느리면 5초를 다 기다린 뒤 5분 동안 구글만 써서, 하루 두 시간 넘게
    번역 품질이 떨어졌다(2026-11 실측 하루 27회). 연달아 느릴 때만 잠깐 쉰다."""
    if GEMINI_KEY and time.time() >= _gem["off_until"]:
        box = []
        t = threading.Thread(target=lambda: box.append(gemini(text, lang, names)), daemon=True)
        t.start()
        t.join(GEMINI_PATIENCE)
        if t.is_alive():
            now = time.time()
            if now - _gem["slow_at"] > GEMINI_PATIENCE:    # 동시에 느린 여러 건은 한 번으로
                _gem["slow"], _gem["slow_at"] = _gem["slow"] + 1, now
            if _gem["slow"] >= 3:
                _gem["slow"] = 0
                _gem["off_until"] = time.time() + GEMINI_SLOW_COOLDOWN
                log("Gemini 가 연달아 느림 -> %d초간 구글 번역으로" % GEMINI_SLOW_COOLDOWN)
            out = web_translate(text, lang)
            if not out:
                t.join(GEMINI_TIMEOUT)
            return (box[0] if box else None) or out    # 그 사이 Gemini 가 답했으면 그쪽
        _gem["slow"] = 0
        if box and box[0]:
            return box[0]
    return web_translate(text, lang)
