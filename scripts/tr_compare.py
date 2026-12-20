#!/usr/bin/env python3
"""일회성: 같은 헤드라인을 Gemini 모델별로 번역해 품질·속도 비교. 텔레그램 발송 없음."""
import json, re, time
import wscn_relay as w

BASE = "models/gemini-3.5-flash-lite"
S = json.load(open("scripts/tr_samples.json", encoding="utf-8"))
allm = [m for m in w._gem_req("/models?pageSize=200").get("models", [])
        if "generateContent" in (m.get("supportedGenerationMethods") or [])]
names = [m["name"] for m in allm]
print("텍스트 모델 전체:", [n.split("/")[1] for n in names if re.search(r"gemini-(3\.[5-9]|[4-9])", n)
                         and not re.search(r"tts|image|live|audio|transcribe|embedding|robotics", n)])
# 3.5 Flash-Lite 보다 새 텍스트 모델 후보(Flash/Flash-Lite/Hydrogen 등 무료 가능성 있는 것)
cand = [n for n in names if re.search(r"gemini-(3\.[6-9]|[4-9])", n)
        and not re.search(r"tts|image|live|audio|transcribe|embedding|robotics|pro|carbon|neon|argon", n)]
MODELS = [BASE] + cand
print("비교 대상:", [m.split("/")[1] for m in MODELS])
stats = {}
for src, items in (("English", S["en"]), ("Chinese", S["zh"])):
    for text in items:
        print("\n■", text)
        for m in MODELS:
            w._gem_model = m
            w._gem_off_until = 0
            t0 = time.time()
            out = w.gemini_translate(text, src=src, timeout=20)
            dt = time.time() - t0
            st = stats.setdefault(m, [0, 0, 0.0])
            st[0] += 1; st[1] += out is not None; st[2] += dt
            print("  %-26s %4.1fs  %s" % (m.split("/")[1], dt, out))
            time.sleep(1)
print("\n== 요약 (성공/시도, 평균초)")
for m, (n, ok, t) in stats.items():
    print("  %-26s %d/%d  %.2fs" % (m.split("/")[1], ok, n, t / n))
