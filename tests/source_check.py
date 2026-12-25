"""일회성: 추천 후보 출처가 깃허브 러너에서 열리는지, 무엇을 주는지 본다."""
import json, re, time, urllib.request, urllib.error
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
def get(u, data=None, **h):
    t = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(u, data=data, headers=dict({"User-Agent": UA}, **h)), timeout=12) as r: b, s = r.read(), r.status
    except urllib.error.HTTPError as e: b, s = b"", e.code
    except Exception as e: return "실패 %s" % repr(e)[:80], b"", time.time() - t
    return s, b, time.time() - t
U = {"네이버 코스피 수급": "https://m.stock.naver.com/api/index/KOSPI/trend", "네이버 코스닥 수급": "https://m.stock.naver.com/api/index/KOSDAQ/trend",
     "네이버 시총 상위": "https://m.stock.naver.com/api/stocks/marketValue/KOSPI?page=1&pageSize=5",
     "DART 오늘 공시 RSS": "https://dart.fss.or.kr/api/todayRSS.xml", "KIND 오늘 공시": "https://kind.krx.co.kr/disclosure/todaydisclosure.do?method=searchTodayDisclosureMain",
     "Jin10 속보": "https://www.jin10.com/flash_newest.js", "한국은행 보도자료 RSS": "https://www.bok.or.kr/portal/bbs/B0000552/news.rss?menuNo=200761",
     "연준 보도자료 RSS": "https://www.federalreserve.gov/feeds/press_all.xml", "네이버 증시 뉴스 속보": "https://m.stock.naver.com/api/news/list?category=mainnews&page=1&pageSize=5",
     "인포맥스 RSS": "https://news.einfomax.co.kr/rss/allArticle.xml", "연합뉴스 경제 RSS": "https://www.yna.co.kr/rss/economy.xml"}
for n, u in U.items():
    s, b, t = get(u); x = b.decode("utf-8", "replace")
    print("%-18s %s %.2f초 %d바이트 | %s" % (n, s, t, len(b), re.sub(r"\s+", " ", x)[:230]))
s, b, t = get("https://dart.fss.or.kr/dsac001/search.ax", data=b"currentPage=1&maxResults=15&selectDate=2026.12.24&mdayCnt=0", **{"Referer": "https://dart.fss.or.kr/dsac001/mainAll.do", "X-Requested-With": "XMLHttpRequest"})
print("DART 목록", s, "%.2f초" % t, len(b), re.findall(r"openReportViewer\('(\d+)'", b.decode("utf-8", "replace"))[:3])
