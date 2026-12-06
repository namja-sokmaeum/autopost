"""@namja_sokmaeum 휴대폰 알림

워크플로 마지막에 한 번 실행돼서, 이번 실행에서 일어난 일을 디스코드나 텔레그램으로 보낸다.
  - 업로드 완료 (제목, 인스타 링크, 남은 대기열)  ← 매일 오는 이 메시지가 "살아 있다"는 신호
  - 새 게시물 생성 (올라갈 날짜, 캡션, 카드 이미지, posts.json 수정 링크)
  - 실패 (모드, 그날 업로드 여부, 실행 로그 링크)
  - 토큰 만료 임박 (만료 7일 전부터 위 메시지에 경고를 붙임)
  - check 모드: 테스트 메시지

이번 실행에서 무엇을 올리고 만들었는지는 publish.mjs와 generate.py가
$RUNNER_TEMP/notify_*.json에 남겨 둔 걸 읽는다. (RUNNER_TEMP는 실행마다 비워짐)

환경변수 (둘 중 하나만 설정하면 됨, 둘 다 없으면 아무것도 안 보내고 넘어감)
  DISCORD_WEBHOOK_URL                  디스코드 채널 웹훅 주소
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 텔레그램 봇 토큰과 내 채팅 ID
그 밖에
  IG_TOKEN_EXPIRES  (선택) 인스타 토큰 만료일 YYYY-MM-DD
  JOB_STATUS        워크플로의 job.status (success / failure / cancelled)
  NOTIFY_DRY_RUN    1이면 보내지 않고 보낼 내용만 출력 (테스트용)

알림이 실패해도 워크플로는 실패로 만들지 않는다.

실행: python3 notify.py
"""
import datetime
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KST = datetime.timezone(datetime.timedelta(hours=9))
WEEKDAY = "월화수목금토일"
TOKEN_WARN_DAYS = 7
UPLOAD_HOUR = "밤 9시"

ENV = os.environ.get
MODE = ENV("MODE", "publish")
STATUS = ENV("JOB_STATUS", "success")
DRY = ENV("NOTIFY_DRY_RUN") == "1"
TEMP = Path(ENV("RUNNER_TEMP")) if ENV("RUNNER_TEMP") else None  # 로컬 실행이면 없음
SERVER = ENV("GITHUB_SERVER_URL", "https://github.com")
REPO = ENV("GITHUB_REPOSITORY", "")
RUN_URL = f"{SERVER}/{REPO}/actions/runs/{ENV('GITHUB_RUN_ID', '')}" if REPO else ""
EDIT_URL = f"{SERVER}/{REPO}/edit/main/posts.json" if REPO else ""
IMAGE_BASE = ENV("IMAGE_BASE_URL", "")


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def plain(text):
    return text.replace("[", "").replace("]", "").replace("\n", " ")


def fmt_day(day):
    return f"{day.month}/{day.day}({WEEKDAY[day.weekday()]})"


# ---------- 보내기 ----------

def http_json(url, payload):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        # 디스코드는 기본 Python User-Agent를 막아서 직접 지정
        headers={"content-type": "application/json", "user-agent": "namja-autopost/1.0"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.status


def send(text, images=()):
    """설정된 채널로 글과 이미지(최대 10장)를 보낸다. 실패해도 예외를 밖으로 안 던짐."""
    images = list(images)[:10]
    if DRY:
        print("----- [보낼 메시지] -----\n" + text)
        for u in images:
            print("  [이미지]", u)
        return
    discord = ENV("DISCORD_WEBHOOK_URL")
    tg_token, tg_chat = ENV("TELEGRAM_BOT_TOKEN"), ENV("TELEGRAM_CHAT_ID")
    if not discord and not (tg_token and tg_chat):
        print("알림 채널이 설정되지 않아 건너뜀 (README의 '알림 설정' 참고)")
        return
    try:
        if discord:
            http_json(discord, {
                "content": text[:2000],
                "embeds": [{"image": {"url": u}} for u in images],
                "allowed_mentions": {"parse": []},
            })
        if tg_token and tg_chat:
            api = f"https://api.telegram.org/bot{tg_token}"
            http_json(f"{api}/sendMessage", {
                "chat_id": tg_chat, "text": text[:4000],
                "link_preview_options": {"is_disabled": True}})
            if len(images) == 1:
                http_json(f"{api}/sendPhoto", {"chat_id": tg_chat, "photo": images[0]})
            elif images:
                http_json(f"{api}/sendMediaGroup", {
                    "chat_id": tg_chat,
                    "media": [{"type": "photo", "media": u} for u in images]})
        print("알림 보냄")
    except (urllib.error.URLError, OSError) as e:
        detail = e.read().decode(errors="replace")[:300] if isinstance(e, urllib.error.HTTPError) else ""
        print(f"알림 보내기 실패 (워크플로는 계속): {e} {detail}")


# ---------- 메시지 만들기 ----------

def token_warning(always=False):
    """토큰 만료가 가까우면 경고 문장을 돌려준다. always면 남은 기간도 알려줌."""
    raw = (ENV("IG_TOKEN_EXPIRES") or "").strip()
    if not raw:
        return "ℹ️ IG_TOKEN_EXPIRES 변수가 없어서 토큰 만료일을 확인 못 해요." if always else ""
    try:
        expires = datetime.date.fromisoformat(raw)
    except ValueError:
        return f"⚠️ IG_TOKEN_EXPIRES 형식이 이상해요 (YYYY-MM-DD): {raw}"
    left = (expires - datetime.datetime.now(KST).date()).days
    if left < 0:
        return f"🚨 인스타 토큰이 {fmt_day(expires)}에 만료됐어요. 새로 발급해서 IG_TOKEN 시크릿과 IG_TOKEN_EXPIRES 변수를 바꿔주세요."
    if left <= TOKEN_WARN_DAYS:
        return f"⚠️ 인스타 토큰 만료 D-{left} ({fmt_day(expires)}). 새로 발급해서 IG_TOKEN 시크릿과 IG_TOKEN_EXPIRES 변수를 바꿔주세요."
    return f"🔑 토큰 만료까지 {left}일 ({fmt_day(expires)})" if always else ""


def upload_day(index, published):
    """대기열 index번째 게시물이 올라갈 날짜. 하루 1개, 오늘 업로드가 이미 됐으면 내일부터."""
    today = datetime.datetime.now(KST).date()
    last = published[-1]["at"] if published else None
    done_today = False
    if last:
        at = datetime.datetime.fromisoformat(last.replace("Z", "+00:00")).astimezone(KST)
        done_today = at.date() == today
    return today + datetime.timedelta(days=index + (1 if done_today else 0))


def image_urls(post):
    if not IMAGE_BASE:
        return []
    return [f"{IMAGE_BASE}/{post['id']}_{i:02d}.jpg" for i in range(1, len(post["slides"]) + 1)]


def main():
    queue = load(ROOT / "posts.json", [])
    published = load(ROOT / "published.json", [])
    uploaded = load(TEMP / "notify_uploaded.json", None) if TEMP else None
    made_ids = load(TEMP / "notify_made.json", []) if TEMP else []

    if STATUS != "success":
        lines = [f"❌ 자동 업로드 실패 ({MODE})"]
        if uploaded:
            lines.append(f"오늘 게시물 업로드는 됐어요: {uploaded['title']}")
            lines.append("(그 뒤 단계에서 실패. 기록이 저장됐는지 꼭 확인)")
        if RUN_URL:
            lines.append(f"로그: {RUN_URL}")
        lines.append(token_warning())
        send("\n".join(l for l in lines if l))
    elif MODE == "check":
        send("\n".join(["🔔 알림 테스트: 인스타 연결 확인 성공, 알림 채널도 정상이에요.",
                        f"대기열 {len(queue)}개",
                        token_warning(always=True)]))
    elif uploaded:
        lines = [f"✅ 오늘 업로드 완료: {uploaded['title']}"]
        if uploaded.get("permalink"):
            lines.append(uploaded["permalink"])
        lines.append(f"남은 대기열 {len(queue)}개")
        lines.append(token_warning())
        send("\n".join(l for l in lines if l))

    by_id = {p["id"]: p for p in queue}
    if made_ids and not DRY:
        time.sleep(5)  # 방금 push한 이미지가 raw.githubusercontent에서 열릴 때까지 잠깐 대기
    for pid in made_ids:
        post = by_id.get(pid)
        if not post:
            continue
        idx = queue.index(post)
        day = upload_day(idx, published)
        tag = f" · {post['event']}" if post.get("event") else ""
        lines = [f"🆕 새 게시물 준비됨 → {fmt_day(day)} {UPLOAD_HOUR}쯤 업로드{tag}",
                 f"«{plain(post['slides'][0]['title'])}»", "", post["caption"], ""]
        if EDIT_URL:
            lines.append(f"빼거나 고치려면 (아무것도 안 하면 그대로 올라가요): {EDIT_URL}")
        send("\n".join(lines), image_urls(post))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # 알림 때문에 워크플로가 실패하지 않게
        print(f"알림 단계 오류 (워크플로는 계속): {type(e).__name__}: {e}")
