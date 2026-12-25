# -*- coding: utf-8 -*-
"""이 봇이 글을 올리는 텔레그램 채널."""
import os
import time

import botlib

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DRY_RUN = os.environ.get("DRY_RUN") == "1"      # 보내지 않고 화면에만 찍는다


class NotDelivered(Exception):
    """확실히 안 갔다. 나중에 다시 보내도 겹치지 않는다."""


def kst(fmt, epoch=None):
    """한국 시각을 글자로."""
    return time.strftime(fmt, time.gmtime((time.time() if epoch is None else epoch) + 9 * 3600))


def log(msg):
    print("[%s] %s" % (kst("%H:%M:%S"), msg), flush=True)


botlib.log = log


def post(text, quote_from=None):
    """채널에 보낸다. 확실히 안 갔을 때만 NotDelivered 를 올린다. 갔는지 알 수 없거나(응답 없음)
    글 자체가 거부된 경우는 다시 보내면 안 되므로 기록만 남긴다."""
    if DRY_RUN:
        print("┌ 보낼 글\n%s\n└" % text, flush=True)
        return
    result, why = botlib.send_message(TOKEN, CHAT_ID, text, quote_from)
    if result != "ok":
        log("텔레그램 전송 %s (%s): %s" % (result, why, text.split("\n")[0][:60]))
    if result in ("config", "not_sent"):
        raise NotDelivered(why)
