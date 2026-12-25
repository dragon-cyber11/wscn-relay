#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""华尔街见闻 7x24 快讯 -> 텔레그램. 속보(lives)만 중계."""

import html, json, os, re, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# 11/24 wallstcn.com 의 api 하위 도메인이 DNS 에서 사라졌다(NXDOMAIN). 사이트가
# 지금 쓰는 주소(웹 번들에서 확인)를 앞에 두고, 옛 주소는 되살아날 때를 대비해 뒤에 둔다.
HOSTS = ["https://api-one-wscn.awtmt.com",
         "https://api-one.wallstcn.com", "https://api.wallstcn.com"]
CHANNEL = os.environ.get("WSCN_CHANNEL", "global")
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

RUN_SECONDS = int(os.environ.get("RUN_SECONDS", "600"))
POLL_INTERVAL = float(os.environ.get("POLL_INTERVAL", "1.0"))
COMMIT_EVERY = int(os.environ.get("COMMIT_EVERY", "600"))
INIT_ONLY = os.environ.get("INIT_ONLY", "0") == "1"

STATE_DIR = ".state"
F_LAST_ID = STATE_DIR + "/wscn_last_id.txt"
F_HEARTBEAT = STATE_DIR + "/wscn_heartbeat.txt"
F_SENT = STATE_DIR + "/wscn_sent_titles.json"
F_BLOCK_ALERT = STATE_DIR + "/wscn_block_alert.txt"

KST = timezone(timedelta(hours=9))
CST = timezone(timedelta(hours=8))   # API가 문자열 시각을 주면 베이징 시간이다
SEND_GAP = 3.5
MAX_PER_CYCLE = 18
TITLE_MAX = 1200
BACKFILL_MAX = 200
SEND_BACKOFF = 30           # 전송 실패 후 다음 시도까지 (핫루프 방지)
MAX_TIMEOUT_RETRY = 3       # 거절 직후 타임아웃 재시도 상한 (중복 폭탄 방지)
REJECT_WINDOW = 60          # "방금 거절당했다"로 볼 시간 창
TRANSLATE_TRIES = 3         # gtx 가 간헐적으로 500 을 뱉는다 -> 재시도
TRANSLATE_BACKOFF = (0.5, 1.5)   # 시도 사이 대기 (길이 = TRANSLATE_TRIES-1)
BLOCK_ALERT_COOLDOWN = 3600  # 403 차단 경고 재발송 간격
COMMIT_TAIL_GUARD = 30      # 종료 직전이면 주기 커밋을 건너뛴다 (중복 커밋 방지)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# 400 중 "설정이 틀렸다"는 것들 — 절대 뉴스를 버리면 안 되고 무한 재시도
CONFIG_400 = ("chat not found", "not a member", "not enough rights",
              "chat_id is empty", "bot was blocked", "bot was kicked",
              "chat is deactivated", "have no rights", "user is deactivated")
_last_reject = 0.0   # 마지막으로 명시적 거절을 받은 시각
_reject_count = 0    # 이번 실행에서 받은 명시적 거절 총 횟수


class Blocked(Exception):
    """모든 경로가 403 — 러너 IP가 차단됨. 잡을 끝내고 새 러너를 받아야 함."""


class RateLimited(Exception):
    """모든 경로가 429 — 잠시 쉬면 풀린다. 러너를 버릴 이유는 없음."""


HDRS = [
    {"Accept": "application/json, text/plain, */*",
     "Referer": "https://wallstreetcn.com/live/global",
     "Origin": "https://wallstreetcn.com"},
    {"Accept": "application/json, text/plain, */*",
     "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
     "Referer": "https://wallstreetcn.com/"},
    {"Accept": "application/json, text/plain, */*",
     "Accept-Language": "zh-CN,zh;q=0.9",
     "Referer": "https://wallstreetcn.com/",
     "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors",
     "Sec-Fetch-Site": "same-site"},
]

# ── 개별종목 공시 걸러내기 ──
# 원칙: 절대 진짜 뉴스를 버리지 않는다. 애매하면 통과시킨다.
FILTER_NOISE = os.environ.get("FILTER_NOISE", "1") == "1"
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


def noise_reason(t):
    """잡음이면 (True, 사유). 아니면 (False, '')"""
    if not FILTER_NOISE:
        return False, ""
    if NOISE_STRONG.search(t):
        return True, "disclosure"
    m = COLON_RE.match(t)
    if m and not any(x in m.group(1) for x in NOT_COMPANY) \
           and NOISE_WEAK.search(t):
        return True, "company"
    if TICKER_RE.search(t):
        return True, "ticker"
    m = COLON_WIDE.match(t)
    head = m.group(1) if m else t[:14]
    if not any(x in head for x in NOT_COMPANY) and CORP_SFX.search(head):
        return True, "corp"
    return False, ""


def log(m):
    print("[%s] %s" % (datetime.now(KST).strftime("%H:%M:%S"), m), flush=True)


def http_json(path, timeout=10):
    """
    호스트 2개 x 헤더 3종을 전부 시도한다.
    5xx 같은 일시적 오류에서 폴백 호스트를 못 쓰면 안 되므로 어떤 실패든 다음
    조합으로 넘어가고, 모든 조합이 실패했을 때만 원인을 분류해서 올린다.
      전부 403 -> Blocked   (러너 IP 차단, 러너 교체 필요)
      전부 429 -> RateLimited (레이트리밋, 잠시 쉬면 됨)
    """
    saw_403 = False
    saw_429 = False
    last_err = "unknown"
    for host in HOSTS:
        for h in HDRS:
            hh = {"User-Agent": UA}
            hh.update(h)
            try:
                req = urllib.request.Request(host + path, headers=hh)
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                last_err = "HTTP %d" % e.code
                if e.code == 403:
                    saw_403 = True
                elif e.code == 429:
                    saw_429 = True
                continue
            except Exception as e:
                last_err = "%s: %s" % (type(e).__name__, e)
                continue
    if saw_403:
        raise Blocked("all routes 403 (runner IP blocked)")
    if saw_429:
        raise RateLimited("all routes 429 (rate limited)")
    raise RuntimeError("all routes failed (%s)" % last_err)


def read_text(p, d=""):
    try:
        return open(p, encoding="utf-8").read().strip()
    except Exception:
        return d


def write_text(p, s):
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(s)


def load_sent():
    """항목 하나가 깨졌다고 중복 방지 맵 전체를 버리지 않는다."""
    try:
        d = json.load(open(F_SENT, encoding="utf-8"))
    except Exception as e:
        log("sent 로드 실패(%s) -> 빈 맵으로 시작" % type(e).__name__)
        return {}
    if not isinstance(d, dict):
        return {}
    c = time.time() - 86400
    return {k: v for k, v in d.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > c}


def save_sent(d):
    c = time.time() - 86400
    write_text(F_SENT, json.dumps(
        {k: v for k, v in d.items() if v > c}, ensure_ascii=False))


_tr = {}
_tr_fail = 0   # 재시도를 다 쓰고도 실패해서 원문으로 나간 건수


def _parse_gtx(d):
    """translate_a/single(gtx) 응답: d[0] = [[번역,원문,...], ...]."""
    return "".join(s[0] for s in d[0] if s and s[0]).strip()


def _parse_t(d):
    """translate_a/t(dict-chrome-ex) 응답: ["번역"] 또는 [["번역","원문"]]."""
    if not isinstance(d, list) or not d:
        return ""
    x = d[0]
    if isinstance(x, list):
        x = x[0] if x else ""
    return (x or "").strip() if isinstance(x, str) else ""


# 번역 엔드포인트를 순서대로 시도한다. 구글은 GitHub 러너 같은 데이터센터
# IP 를 간헐적으로 429/403 로 막는데, 호스트마다 차단 여부가 달라서 한 곳이
# 막혀도 다른 곳으로 번역이 나간다. 하나만 쓰면 그 호스트가 막히는 순간
# 중국어 원문이 그대로 채널에 나간다(다른 봇에서 겪은 문제).
TRANSLATE_EP = [
    ("googleapis/gtx",
     "https://translate.googleapis.com/translate_a/single"
     "?client=gtx&sl=zh-CN&tl=ko&dt=t&q=%s", _parse_gtx),
    ("clients5/dict",
     "https://clients5.google.com/translate_a/t"
     "?client=dict-chrome-ex&sl=zh-CN&tl=ko&q=%s", _parse_t),
    ("google.com/gtx",
     "https://translate.google.com/translate_a/single"
     "?client=gtx&sl=zh-CN&tl=ko&dt=t&q=%s", _parse_gtx),
]


# ── Gemini(LLM) 번역 — 1순위. 실패하면 기존 구글 번역 체인으로 넘어간다 ──
# 키(GEMINI_API_KEY 시크릿)가 없으면 아예 안 쓰고 예전처럼 동작한다.
# 무료 티어 한도(하루 수백~천여 회, 모델마다 다름)를 넘거나 키가 막히면
# 일정 시간 Gemini 를 건너뛴다. 건마다 헛시도하면 속보가 그만큼 늦어진다.
# 모델 이름은 자주 바뀌므로 박아두지 않고, 키로 쓸 수 있는 모델 목록에서
# Flash-Lite 최신 버전을 고른다(GEMINI_MODEL 환경변수로 덮어쓸 수 있다).
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip()
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_COOLDOWN = 900        # 거절(한도·권한) 후 Gemini 를 쉬는 시간(초)
GEMINI_SLOW_COOLDOWN = 300   # 타임아웃(느림) 후 쉬는 시간(초)
_gem_off_until = 0.0
_gem_model = None            # 프로세스당 한 번만 고른다
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _gem_req(path, body=None, timeout=8):
    # 키는 URL 이 아니라 헤더로 보낸다. URL 에 넣으면 오류 로그에 찍힐 수 있다.
    req = urllib.request.Request(
        GEMINI_BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"x-goog-api-key": GEMINI_KEY,
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _ver(name):
    """'models/gemini-3.5-flash-lite' -> (3, 5). 정렬용."""
    m = re.search(r"gemini-(\d+)(?:\.(\d+))?", name)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


def _gem_pick_model():
    global _gem_model
    if _gem_model is not None:
        return _gem_model
    if GEMINI_MODEL:
        _gem_model = GEMINI_MODEL if GEMINI_MODEL.startswith("models/") \
            else "models/" + GEMINI_MODEL
        return _gem_model
    d = _gem_req("/models?pageSize=200", timeout=8)
    ok = [m["name"] for m in d.get("models", [])
          if "generateContent" in (m.get("supportedGenerationMethods") or [])
          and "gemini" in m.get("name", "")]

    def rank(n):
        # Flash-Lite > Flash, 정식 > 미리보기, 그다음 버전 높은 순
        tier = 2 if "flash-lite" in n else 1 if "flash" in n else 0
        stable = 0 if re.search(r"preview|exp|tts|image|live|audio|thinking", n) else 1
        return (tier, stable, _ver(n))
    ok = [n for n in ok if "flash" in n]
    if not ok:
        raise RuntimeError("쓸 수 있는 flash 모델 없음")
    _gem_model = max(ok, key=rank)
    log("Gemini 모델 선택: %s" % _gem_model)
    return _gem_model


def _gem_http_wait(e):
    """
    Gemini HTTP 오류를 보고 (쉴 초, 사유)를 돌려준다. 0 이면 쉬지 않는다.

    400 은 두 종류다. 키·지역·결제처럼 모든 요청이 똑같이 실패하는 것
    (API_KEY_INVALID, FAILED_PRECONDITION)은 쉬어야 하지만, 특정 문장만
    거절된 INVALID_ARGUMENT 는 다음 건엔 멀쩡하므로 쉬면 손해다.
    """
    global _gem_model
    try:
        err = json.loads(e.read().decode("utf-8", "replace")).get("error") or {}
    except Exception:
        err = {}
    status = err.get("status") or ""
    reasons = [d.get("reason", "") for d in err.get("details") or []]
    why = next((r for r in reasons if r), status) or "?"
    if e.code == 429:
        # 무료 한도. 서버가 알려준 재시도 시각(예: "37s")이 있으면 그만큼만 쉰다.
        for d in err.get("details") or []:
            m = re.match(r"(\d+)", str(d.get("retryDelay", "")))
            if m:
                return min(max(int(m.group(1)) + 1, 30), GEMINI_COOLDOWN), why
        return GEMINI_COOLDOWN, why
    if e.code == 404:
        _gem_model = None      # 모델이 내려갔다. 다음엔 목록에서 다시 고른다.
        return GEMINI_SLOW_COOLDOWN, why
    if e.code in (401, 403):
        return GEMINI_COOLDOWN, why
    if e.code == 400 and ("API_KEY" in why or status == "FAILED_PRECONDITION"):
        return GEMINI_COOLDOWN, why
    if e.code >= 500:
        return 60, why         # 구글 쪽 일시 장애
    return 0, why


def gemini_translate(text, src="Chinese", timeout=8):
    """성공하면 번역문, 안 쓰거나 실패하면 None (호출자가 폴백)."""
    global _gem_off_until
    if not GEMINI_KEY or time.time() < _gem_off_until or not text:
        return None
    prompt = (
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
        "- Output only the Korean translation, nothing else.\n\n%s" % (src, text))
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 1024},
        # 전쟁·제재 같은 뉴스가 안전 필터에 걸려 빈 응답이 오는 걸 줄인다
        "safetySettings": [
            {"category": c, "threshold": "BLOCK_NONE"} for c in (
                "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
                "HARM_CATEGORY_SEXUALLY_EXPLICIT",
                "HARM_CATEGORY_DANGEROUS_CONTENT")],
    }
    def ask(b):
        d = _gem_req("/%s:generateContent" % model, b, timeout=timeout)
        parts = (((d.get("candidates") or [{}])[0].get("content") or {})
                 .get("parts") or [])
        return "".join(p.get("text", "") for p in parts).strip()

    try:
        model = _gem_pick_model()
        out = ask(body)
        if out and _HAN.search(out):
            # 한자가 섞였으면 한 번만 고쳐 쓰게 한다. 구글로 바로 넘기면 숫자·통화
            # 오역(千亿级 -> '수천억 달러')이 더 나쁠 때가 있다.
            retry = dict(body)
            retry["contents"] = body["contents"] + [
                {"role": "model", "parts": [{"text": out}]},
                {"role": "user", "parts": [{"text":
                    "Your answer contains Chinese characters. Rewrite it in "
                    "Hangul only, same meaning. Output only the translation."}]}]
            out = ask(retry)
        # 모델이 번역문 전체를 따옴표로 감쌌을 때만 벗긴다(문장 안 따옴표는 유지)
        if len(out) >= 2 and out[0] in '"“' and out[-1] in '"”' \
                and out[1:-1].count('"') == 0:
            out = out[1:-1].strip()
        # 번역 대신 원문을 되돌려 줬거나 빈 응답이면 실패로 본다
        if not out or out == text.strip():
            return None
        # 한자가 한 글자라도 섞이면(産 같은 것) 구글 번역으로 넘긴다
        if _HAN.search(out):
            log("Gemini 결과에 한자 섞임(재요청 후에도) -> 구글 번역으로")
            return None
        return out
    except urllib.error.HTTPError as e:
        wait, why = _gem_http_wait(e)
        if wait:
            _gem_off_until = time.time() + wait
            log("Gemini HTTP %d(%s) -> %d초간 구글 번역으로" % (e.code, why, wait))
        else:
            # 이 문장만의 문제(입력 거절 등). 전체를 쉬지 않고 이번 건만 넘긴다.
            log("Gemini HTTP %d(%s) -> 이번 건만 구글 번역으로" % (e.code, why))
        return None
    except Exception as e:
        # 느려서 타임아웃이 나면 잠깐 쉰다. 계속 두드리면 건마다 타임아웃만큼 밀린다.
        slow = isinstance(e, TimeoutError) or isinstance(
            getattr(e, "reason", None), TimeoutError)
        if slow:
            _gem_off_until = time.time() + GEMINI_SLOW_COOLDOWN
        log("Gemini 실패(%s)%s -> 구글 번역으로" % (
            type(e).__name__, " %d분 쉼" % (GEMINI_SLOW_COOLDOWN // 60) if slow else ""))
        return None


# 중국 매체가 쓰는 '我国'(우리나라)은 중국이다. 그대로 옮기면 한국 얘기로 읽힌다.
# 다른 나라 사람의 말("伊朗总统：我国…")은 그 나라 얘기라 건드리지 않는다.
FOREIGN_SPEAKER = re.compile(
    r"^[^：:]*(美|俄|日本|韩|朝鲜|英国|法国|德国|欧|伊朗|以色列|以总理|乌|印|加拿大|澳|"
    r"巴西|土耳其|沙特|越南|特朗普|普京|泽连斯基|内塔尼亚胡)[^：:]*[：:]")


def our_country(t):
    return t if FOREIGN_SPEAKER.match(t) else t.replace("我国", "中国")


def translate(t):
    """
    번역. Gemini(키 있을 때) -> 구글 엔드포인트 여러 개 -> 원문 순(봇은 안 멈춤).

    한 호스트가 막히거나(429/403) 500·빈응답을 줘도 다음 호스트로 넘어간다.
    엔드포인트를 다 돌리고도 안 되면 한 라운드 쉬었다 다시 시도하고, 그래도
    안 되면 그때만 원문(중국어)을 내보낸다.
    """
    global _tr_fail
    if not t:
        return ""
    k = t[:500]
    if k in _tr:
        return _tr[k]
    src = our_country(t)[:4500]
    out = gemini_translate(src, "Chinese")
    if out:
        _tr[k] = out
        return out
    q = urllib.parse.quote(src)
    last = "unknown"
    for att in range(1, TRANSLATE_TRIES + 1):
        for name, tmpl, parse in TRANSLATE_EP:
            try:
                req = urllib.request.Request(tmpl % q, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=8) as r:
                    d = json.loads(r.read().decode("utf-8", "replace"))
                out = parse(d)
                if out:
                    if att > 1 or name != TRANSLATE_EP[0][0]:
                        log("translate ok (%s, %d회째)" % (name, att))
                    _tr[k] = out
                    return out
                last = "%s empty" % name
            except urllib.error.HTTPError as e:
                last = "%s HTTP %d" % (name, e.code)
            except Exception as e:
                last = "%s %s" % (name, type(e).__name__)
        # 한 라운드에서 모든 호스트가 실패 -> 잠깐 쉬고 다시
        if att < TRANSLATE_TRIES:
            time.sleep(TRANSLATE_BACKOFF[att - 1])
    _tr_fail += 1
    log("translate fail (%d회, %s) -> 원문 사용" % (att, last))
    return t


def _u16(s):
    """텔레그램 entity 오프셋/길이 단위(UTF-16 코드 단위)."""
    return len(s.encode("utf-16-le")) // 2


def tg_send(text, quote_from=None):
    """
    전송 판정 규칙
      200            -> 성공
      429            -> 서버가 명시적 거절, 대기 후 재시도
      400/401        -> 명시적 거절 = 확실히 미전송. 원인을 분류해서 반환
      응답 없음(타임아웃) -> 전달 여부 불명
         - 최근 REJECT_WINDOW 초 안에 명시적 거절이 없었다면:
           중복 폭탄을 피하려고 '보낸 것'으로 간주
         - 방금 거절당하던 중이었다면: 실패로 간주 (뉴스 유실 방지)
    """
    global _last_reject, _reject_count
    if not BOT_TOKEN or not CHAT_ID:
        return False, "no_credentials"
    url = "https://api.telegram.org/bot%s/sendMessage" % BOT_TOKEN
    fields = {"chat_id": CHAT_ID, "text": text,
              "disable_web_page_preview": "true"}
    # 원문·시간을 텔레그램 인용 블록(왼쪽 세로줄)으로. quote_from(문자 위치)부터
    # 끝까지. entity 방식이라 본문에 HTML 이스케이프가 필요 없다.
    if quote_from is not None and 0 < quote_from < len(text):
        fields["entities"] = json.dumps([{
            "type": "blockquote", "offset": _u16(text[:quote_from]),
            "length": _u16(text[quote_from:])}])
    body = urllib.parse.urlencode(fields).encode()
    for _ in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers={
                "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
                _last_reject = 0.0
                return True, "ok"
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                j = json.loads(e.read().decode("utf-8", "replace"))
            except Exception:
                j = {}
            desc = (j.get("description") or "").lower()
            if code == 429:
                w = int(j.get("parameters", {}).get("retry_after", 5))
                log("429 -> sleep %ds" % w)
                time.sleep(min(w + 1, 60))
                continue
            _last_reject = time.time()
            _reject_count += 1
            if code == 401:
                return False, "auth_401"
            if code == 400:
                kind = "cfg" if any(x in desc for x in CONFIG_400) else "msg"
                if kind == "msg" and "entities" in fields:
                    # 인용 서식이 거부됐을 수 있다 -> 서식 없이 딱 한 번 더
                    log("400 (서식 포함) -> 서식 빼고 재시도: %s" % desc[:80])
                    _last_reject = 0.0
                    return tg_send(text)
                log("400/%s: %s" % (kind, desc[:80]))
                return False, "bad400_%s" % kind
            return False, "http_%d" % code
        except Exception as e:
            if time.time() - _last_reject < REJECT_WINDOW:
                # 방금까지 거절당하던 중의 타임아웃 -> 갔을 리 없다
                log("timeout (최근 %d초 내 거절 있었음) -> 실패로 처리, 뉴스 보존"
                    % REJECT_WINDOW)
                return False, "timeout_after_reject"
            log("unknown-state (%s) -> treat as sent" % type(e).__name__)
            return True, "unknown_treated_sent"
    return False, "retry_exhausted"


def alert_once(state_file, cooldown, text):
    """같은 경고가 짧은 간격으로 반복 발송되는 것을 막는다."""
    try:
        last = float(read_text(state_file, "0") or "0")
    except ValueError:
        last = 0.0
    now = time.time()
    if now - last < cooldown:
        log("경고 억제(쿨다운 %ds 남음): %s"
            % (int(cooldown - (now - last)), text[:40]))
        return False
    write_text(state_file, str(now))
    tg_send(text)
    return True


def to_kst(dt_val):
    """실패하면 None. '봇 시각'으로 조용히 대체되지 않게 함."""
    try:
        if isinstance(dt_val, (int, float)):
            ts = float(dt_val)
        else:
            s = str(dt_val).strip()
            if re.fullmatch(r"\d+(\.\d+)?", s):
                ts = float(s)
            else:
                m = re.match(
                    r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})", s)
                if not m:
                    return None
                # 문자열 시각은 UTC가 아니라 베이징 시간으로 온다
                d = datetime(*[int(x) for x in m.groups()], tzinfo=CST)
                return d.astimezone(KST).strftime("%H:%M")
        if ts > 1e11:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(
            KST).strftime("%H:%M")
    except Exception:
        return None


# ── 피드 장애 경고 ──
# 수집이 계속 실패하면 채널에 한 번 알리고, 복구되면 한 번 더 알린다. 10분마다
# 프로세스가 바뀌므로 상태는 .state 파일에 둔다(전에는 프로세스 변수라 매번
# 초기화됐고, 실패 시 continue 로 확인 코드를 건너뛰어 11/24~26 이틀 장애에도
# 한 번도 울리지 않았다).
F_FEED_DOWN = STATE_DIR + "/wscn_feed_down.txt"   # "<실패 시작 epoch> <알림 여부 0/1>"
FEED_ALERT_SEC = 30 * 60


def feed_fail(reason):
    now = time.time()
    try:
        since, sent_flag = read_text(F_FEED_DOWN).split()
        since, sent_flag = float(since), sent_flag == "1"
    except Exception:
        since, sent_flag = now, False
        write_text(F_FEED_DOWN, "%d 0" % now)
    if not sent_flag and now - since >= FEED_ALERT_SEC:
        write_text(F_FEED_DOWN, "%d 1" % since)   # 먼저 기록(중복 방지)
        tg_send("⚠️ 华尔街见闻 속보 수집 장애 (%s) — %d분째 실패 중"
                % (reason, int((now - since) / 60)))


def feed_ok():
    raw = read_text(F_FEED_DOWN)
    if not raw:
        return
    write_text(F_FEED_DOWN, "")
    try:
        since, sent_flag = raw.split()
    except ValueError:
        return
    if sent_flag == "1":
        tg_send("✅ 华尔街见闻 속보 수집 복구 (%d분 만에)"
                % int((time.time() - float(since)) / 60))


MAX_AGE_MIN = 30   # 이보다 오래된 속보는 보내지 않는다(장애 뒤 재개 시 몰아치기 방지)


def _age_min(dt_val):
    """display_time(epoch) 기준 경과 분. 모르면 None(그럼 보낸다)."""
    try:
        ts = float(dt_val)
        if ts > 1e11:
            ts /= 1000.0
        return (time.time() - ts) / 60.0
    except Exception:
        return None


def clean(s):
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", s)
    s = re.sub(r"</p>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def headline(it):
    """快讯은 title이 비어있는 경우가 많음 -> content_text 첫 줄로 대체"""
    t = clean(it.get("title") or "")
    if not t:
        t = clean(it.get("highlight_title") or "")
    if not t:
        t = clean(it.get("content_text") or it.get("content") or "")
        t = t.split("\n")[0].strip()
    return t[:TITLE_MAX]


def fetch(limit=20, cursor=None):
    p = ("/apiv1/content/lives?channel=%s&accept=live&limit=%d"
         % (CHANNEL, limit))
    if cursor:
        p += "&cursor=%s" % cursor
    d = http_json(p)
    if d.get("code") != 20000:
        raise RuntimeError("api code=%s" % d.get("code"))
    dd = d.get("data") or {}
    raw = dd.get("items") or []
    items = [x for x in raw if x.get("type") == "live"]
    # 응답 스키마가 바뀌면 전부 조용히 버려지므로 눈에 보이게 남긴다
    if raw and not items:
        log("경고: 응답 %d건이 전부 type!=live (types=%s) -> 스키마 확인 필요"
            % (len(raw), sorted({str(x.get("type")) for x in raw})))
    elif len(items) < len(raw):
        log("fetch raw=%d live=%d" % (len(raw), len(items)))
    return items, dd.get("next_cursor")


def fetch_since(last_id):
    """API가 한 번에 20건만 줌 -> 마지막 id 만날 때까지 되짚기(최대 200건)"""
    out, cursor, seen = [], None, set()
    while len(out) < BACKFILL_MAX:
        items, nxt = fetch(20, cursor)
        if not items:
            break
        hit = False
        for it in items:
            i = int(it.get("id") or 0)
            if i in seen:
                continue
            seen.add(i)
            if last_id and i <= last_id:
                hit = True
                break
            out.append(it)
        if hit or not nxt or not last_id:
            break
        cursor = nxt
    out.sort(key=lambda x: int(x.get("id") or 0))
    return out


def git(*a):
    try:
        return subprocess.run(["git"] + list(a), capture_output=True,
                              text=True, timeout=60)
    except Exception as e:
        log("git error: %s" % e)
        return None


def _push():
    """타임아웃 등으로 결과를 모르면 실패로 본다(성공으로 넘기면 상태가 유실됨)."""
    p = git("push", "origin", "HEAD:main")
    if p is None:
        log("push 결과 불명(타임아웃) -> 실패로 처리")
        return False
    if p.returncode != 0:
        log("push rc=%d: %s" % (p.returncode, (p.stderr or "")[:200]))
        return False
    return True


def commit_state():
    """rebase 쓰면 충돌로 커밋이 영원히 안 올라감 -> reset --mixed 방식"""
    git("add", "-A", STATE_DIR)
    r = git("diff", "--cached", "--quiet")
    if r is not None and r.returncode == 0:
        return
    stamp = datetime.now(KST).strftime("%m-%d %H:%M")
    cid = ["-c", "user.name=wscn-relay", "-c", "user.email=relay@local"]
    git(*(cid + ["commit", "-m", "state: wscn %s" % stamp]))
    if _push():
        return
    log("push conflict -> fetch + reset --mixed")
    git("fetch", "origin", "main")
    git("reset", "--mixed", "origin/main")
    git("add", "-A", STATE_DIR)
    git(*(cid + ["commit", "-m", "state: wscn resync %s" % stamp]))
    if not _push():
        log("재동기화 후에도 push 실패 -> 다음 주기에 다시 시도")


def heartbeat(**kw):
    p = ["at=%s" % datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")]
    p += ["%s=%s" % (k, v) for k, v in kw.items()]
    write_text(F_HEARTBEAT, " ".join(p) + "\n")


def _counts(d, empty="0"):
    return ",".join("%s:%s" % kv for kv in sorted(d.items())) or empty


# ── 정시 발송 (시황·공포탐욕·FOMC) ──
# GitHub 크론은 지연·누락이 심해(실측 11월: 미국 오전 시황·공탐 장중이 1~1.5시간
# 늦게 뜸) 상시 도는 이 루프에서 보낸다. 슬롯 시각 이후 TICK_CATCHUP_MIN 분
# 안에서만 보낸다(재시작으로 늦어졌을 때 엉뚱한 시각에 나가는 걸 막음).
# 보낸 슬롯은 .state 에 남겨 재시작해도 중복이 안 난다.
# 시간대를 현지로 적으면 서머타임은 zoneinfo 가 알아서 따라간다. 모두 평일만.
def _job(mod, fn, arg):
    return lambda: getattr(__import__(mod), fn)(arg)


# (이름, 시간대, (시, 분), 할 일들 — 순서대로)
TICK_JOBS = [
    ("아시아 마감 시황", "Asia/Seoul", (17, 15), [_job("market", "send", "asia")]),
    ("유럽 마감 시황", "Europe/Berlin", (17, 45), [_job("market", "send", "europe")]),
    ("미국 오전 시황", "America/New_York", (10, 0), [_job("market", "send", "us_am")]),
    ("공탐 장중", "America/New_York", (13, 0), [_job("fng", "send", "미국장 장중")]),
    ("FOMC 폴리마켓", "America/New_York", (16, 0), [lambda: __import__("fomc").main()]),
    ("미국 마감", "America/New_York", (17, 30), [_job("fng", "send", "미국장 마감"),
                                              _job("market", "send", "us")]),
]
F_TICK = STATE_DIR + "/tick_sent.json"
TICK_CATCHUP_MIN = 15
_tick_sent = None


def scheduled_tick():
    global _tick_sent
    if _tick_sent is None:
        try:
            _tick_sent = json.loads(read_text(F_TICK, "{}") or "{}")
        except Exception:
            _tick_sent = {}
    for name, zone, (h, m), steps in TICK_JOBS:
        now = datetime.now(ZoneInfo(zone))
        if now.weekday() >= 5:
            continue
        target = now.replace(hour=h, minute=m, second=0, microsecond=0)
        late = (now - target).total_seconds() / 60.0
        if not 0 <= late < TICK_CATCHUP_MIN:
            continue
        day = now.strftime("%Y-%m-%d")
        if _tick_sent.get(name) == day:
            continue
        _tick_sent[name] = day
        write_text(F_TICK, json.dumps(_tick_sent, ensure_ascii=False))  # 먼저 기록(중복 방지)
        log("정시 발송: %s (현지 %s)" % (name, now.strftime("%H:%M")))
        # 시황은 종목 조회에 10~20초 걸린다. 속보 중계를 그만큼 멈추지 않게 따로 돌린다.
        threading.Thread(target=_run_steps, args=(name, steps), daemon=True).start()


def _run_steps(name, steps):
    for step in steps:
        try:
            step()
        except Exception as e:
            log("%s 발송 실패(속보 중계와 무관): %s" % (name, e))

_spike = None


def spike_tick():
    """급변동 감시(scripts/spike.py). 어떤 오류도 속보 중계를 멈추지 않는다."""
    global _spike
    try:
        if _spike is None:
            import spike as _m
            _spike = _m
        _spike.tick()
    except Exception as e:
        log("급변동 감시 오류(속보 중계와 무관): %s" % e)

def main():
    if not BOT_TOKEN or not CHAT_ID:
        log("FATAL: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 미설정")
        return 1
    os.makedirs(STATE_DIR, exist_ok=True)
    last_id = int(read_text(F_LAST_ID, "0") or "0")
    sent = load_sent()
    log("start ch=%s last_id=%s run=%ds init=%s filter=%s"
        % (CHANNEL, last_id, RUN_SECONDS, INIT_ONLY, FILTER_NOISE))

    if last_id == 0 or INIT_ONLY:
        for att in range(1, 6):
            try:
                items, _ = fetch(20)
                if items:
                    newest = max(int(x.get("id") or 0) for x in items)
                    write_text(F_LAST_ID, str(newest))
                    heartbeat(mode="init", last_id=newest, send="0(init)")
                    commit_state()
                    log("INIT done last_id=%d (전송 안 함)" % newest)
                    return 0
                log("INIT empty items (%d/5)" % att)
            except Blocked as e:
                log("INIT blocked: %s -> 러너 교체 필요" % e)
                return 2
            except RateLimited as e:
                log("INIT rate limited (%d/5): %s" % (att, e))
                time.sleep(30)
                continue
            except Exception as e:
                log("INIT failed (%d/5): %s" % (att, e))
            time.sleep(3)
        return 1

    t0 = tc = tn = time.time()
    total = 0
    feed_reason = "ok"      # 피드(fetch) 상태
    send_reason = "-"       # 마지막 전송 결과 (절대 feed_reason과 섞지 않는다)
    lag = -1
    blocked = 0
    limited = 0
    fails = {}      # id -> 메시지 자체 문제로 거부된 횟수
    tmo = {}        # id -> 거절 직후 타임아웃 횟수
    dropped = 0
    unconfirmed = 0  # 전달 여부 불명인 채로 보낸 것으로 처리한 건수
    filt = {}       # 필터 사유별 건수

    while time.time() - t0 < RUN_SECONDS:
        cyc = time.time()
        send_failed = False
        scheduled_tick()
        spike_tick()
        try:
            fresh = fetch_since(last_id)
            feed_reason = "ok"
            feed_ok()
            blocked = 0
            limited = 0
        except Blocked as e:
            blocked += 1
            feed_reason = "blocked_403"
            feed_fail(feed_reason)
            log("blocked %d/10: %s" % (blocked, e))
            if blocked >= 10:
                # 경고를 먼저 기록해야 쿨다운 상태가 커밋에 함께 올라간다
                alert_once(F_BLOCK_ALERT, BLOCK_ALERT_COOLDOWN,
                           "⚠️ 华尔街见闻 API 403 차단 — 러너를 교체합니다")
                heartbeat(last_id=last_id, send="%d건" % total,
                          reason="blocked_403", exit="reroll_runner")
                save_sent(sent)
                commit_state()
                return 2
            time.sleep(10)
            continue
        except RateLimited as e:
            # 레이트리밋은 러너를 버릴 이유가 없다. 점점 길게 쉬었다 다시 시도.
            limited += 1
            feed_reason = "rate_limited_429"
            feed_fail(feed_reason)
            w = min(30 * limited, 300)
            log("rate limited %d회: %s -> %d초 대기" % (limited, e, w))
            time.sleep(w)
            continue
        except Exception as e:
            feed_reason = "fetch_error:%s" % type(e).__name__
            log("fetch error: %s" % e)
            feed_fail(feed_reason)
            time.sleep(min(POLL_INTERVAL * 5, 10))
            continue

        if fresh:
            tn = time.time()
            n = 0
            for it in fresh:
                if n >= MAX_PER_CYCLE:
                    break
                iid = int(it.get("id") or 0)
                head = headline(it)
                if not head:
                    last_id = max(last_id, iid)
                    write_text(F_LAST_ID, str(last_id))
                    continue
                # 장애 뒤 재개하면 며칠 묵은 속보가 쏟아진다. 오래된 건 보내지 않고 넘긴다.
                age = _age_min(it.get("display_time"))
                if age is not None and age > MAX_AGE_MIN:
                    filt["stale"] = filt.get("stale", 0) + 1
                    last_id = max(last_id, iid)
                    write_text(F_LAST_ID, str(last_id))
                    continue
                key = head[:120]
                if key in sent:
                    last_id = max(last_id, iid)
                    write_text(F_LAST_ID, str(last_id))
                    continue

                nz, why = noise_reason(head)
                if nz:
                    filt[why] = filt.get(why, 0) + 1
                    log("[필터/%s] %s" % (why, head[:44]))
                    last_id = max(last_id, iid)
                    write_text(F_LAST_ID, str(last_id))
                    continue

                ko = translate(head)
                hhmm = to_kst(it.get("display_time"))

                # 번역문은 본문, 원문과 시간은 텔레그램 인용 블록으로 붙인다.
                # 시간은 원문과 같은 줄에 붙인다: "원문 (HH:MM)"
                parts = []
                if ko.strip() != head.strip():
                    parts.append(head)
                if hhmm:
                    parts.append("(%s)" % hhmm)
                msg = ko
                qfrom = None
                if parts:
                    msg = ko + "\n" + " ".join(parts)
                    qfrom = len(ko) + 1
                if len(msg) > 4000:
                    msg = msg[:3990] + "…"

                ok, send_reason = tg_send(msg, quote_from=qfrom)
                if ok:
                    if send_reason == "unknown_treated_sent":
                        # 실제 도달 여부 불명. 눈에 보이게 세어둔다.
                        unconfirmed += 1
                    sent[key] = time.time()
                    total += 1
                    n += 1
                    last_id = max(last_id, iid)
                    write_text(F_LAST_ID, str(last_id))
                else:
                    if send_reason == "bad400_msg":
                        # 이 메시지 하나만의 문제 -> 5회 후 이 건만 버림
                        fails[iid] = fails.get(iid, 0) + 1
                        if fails[iid] >= 5:
                            log("id=%d 메시지 거부 5회 -> 이 건만 건너뜀" % iid)
                            dropped += 1
                            last_id = max(last_id, iid)
                            write_text(F_LAST_ID, str(last_id))
                            continue
                    elif send_reason == "timeout_after_reject":
                        # 전달 여부 불명이 반복 -> 무한 재시도하면 중복 폭탄
                        tmo[iid] = tmo.get(iid, 0) + 1
                        if tmo[iid] >= MAX_TIMEOUT_RETRY:
                            log("id=%d 불명 타임아웃 %d회 -> 중복 방지 위해 "
                                "보낸 것으로 간주" % (iid, tmo[iid]))
                            dropped += 1
                            unconfirmed += 1
                            last_id = max(last_id, iid)
                            write_text(F_LAST_ID, str(last_id))
                            continue
                    # 설정 오류(bad400_cfg/auth_401)는 절대 건너뛰지 않는다
                    log("send failed (%s) -> last_id 유지, 재시도" % send_reason)
                    send_failed = True
                    break
                try:
                    lag = int(time.time() - float(it.get("display_time") or 0))
                except Exception:
                    lag = -1
                time.sleep(SEND_GAP)


        # 종료 직전이면 건너뛴다. 안 그러면 루프 커밋과 최종 커밋이 1초 간격으로
        # 겹쳐 매 사이클 커밋/푸시가 두 번씩 발생한다.
        if (time.time() - tc > COMMIT_EVERY
                and time.time() - t0 < RUN_SECONDS - COMMIT_TAIL_GUARD):
            save_sent(sent)
            heartbeat(last_id=last_id, send="%d건" % total, reason=feed_reason,
                      send_reason=send_reason, lag=lag, rejects=_reject_count,
                      dropped=dropped, unconfirmed=unconfirmed,
                      tr_fail=_tr_fail,
                      filtered=_counts(filt))
            commit_state()
            tc = time.time()

        if send_failed:
            # 1초 간격으로 계속 두드리면 텔레그램에 수천 건 실패요청이 감
            log("전송 실패 -> %d초 대기 후 재시도" % SEND_BACKOFF)
            time.sleep(SEND_BACKOFF)
            continue

        el = time.time() - cyc
        if el < POLL_INTERVAL:
            time.sleep(POLL_INTERVAL - el)

    save_sent(sent)
    heartbeat(last_id=last_id, send="%d건" % total, reason=feed_reason,
              send_reason=send_reason, lag=lag, rejects=_reject_count,
              dropped=dropped, unconfirmed=unconfirmed,
              tr_fail=_tr_fail,
              filtered=_counts(filt),
              exit="normal")
    commit_state()
    log("done sent=%d last_id=%d unconfirmed=%d" % (total, last_id, unconfirmed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
