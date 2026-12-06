"""@namja_sokmaeum 다음 게시물 자동 생성기

posts.json(올라갈 순서대로 쌓인 대기열)이 비어 가면 Claude API로 새 게시물을 만들고,
규칙 검사를 통과하면 카드 이미지까지 만들어 대기열 끝에 붙인다.

실행 방법 (MODE 환경변수로 동작이 바뀜)
  python3 generate.py --plan   생성이 필요한지 확인 + 안 쓰는 이미지 정리 (PIL 필요 없음)
  python3 generate.py          MODE=publish : 대기열이 QUEUE_MIN 개가 될 때까지 생성
                               MODE=generate: 대기열과 상관없이 1개 생성 (품질 확인용)
                               MODE=render  : posts.json을 손으로 고친 뒤 이미지 다시 만들기

필요한 환경변수
  ANTHROPIC_API_KEY  Claude API 키 (생성할 때만)
  CLAUDE_MODEL       (선택) 기본값 claude-sonnet-5-5 (더 아끼려면 claude-haiku-5-5)
  QUEUE_MIN          (선택) 미리 만들어 둘 게시물 수, 기본값 2
  IMAGE_BASE_URL     (선택) 실행 요약에 미리보기 이미지를 띄울 주소

토큰을 아끼는 방법
  - 이미지는 Claude가 아니라 make_cards.py가 그림 (토큰 0)
  - 대기열이 모자랄 때만 호출, 한 번에 게시물 1개 (중복 판정은 저렴한 Haiku)
  - 예시는 줄바꿈·들여쓰기 없이 압축해서 보냄, 이미 다룬 주제는 최근 것만 보냄
  - 규칙 검사는 내 쪽에서 하고, 틀렸을 때만 이유를 붙여 다시 요청 (최대 3번)
"""
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
QUEUE = ROOT / "posts.json"
PUBLISHED = ROOT / "published.json"
EXAMPLES = ROOT / "examples.json"
EVENTS = ROOT / "events.json"
OUT = ROOT / "out"

MODE = os.environ.get("MODE", "publish")
QUEUE_MIN = int(os.environ.get("QUEUE_MIN") or 2)
MODEL = os.environ.get("CLAUDE_MODEL") or "claude-sonnet-5-5"
JUDGE_MODEL = os.environ.get("DEDUP_MODEL") or "claude-haiku-5-5"  # 중복 판정은 짧은 일이라 저렴한 모델로
MAX_TRIES = 3
MAX_PER_RUN = 3     # 한 번 실행에서 최대로 만드는 개수 (요금 폭주 방지)
HISTORY_IN_PROMPT = 40  # 프롬프트에 넣는 '이미 다룬 주제' 수 (중복 검사는 전체로 함)
EVENT_LEAD_DAYS = 2     # 이벤트 당일 기준 며칠 전부터 이벤트 게시물로 만들지
KST = datetime.timezone(datetime.timedelta(hours=9))


# ---------- 파일 ----------

def load(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def plain(text):
    return re.sub(r"[\[\]]", "", text)


def title_of(post):
    return plain(post["slides"][0]["title"]).replace("\n", " ")


# ---------- 중복 주제 확인 ----------

def norm(text):
    return re.sub(r"[^가-힣a-zA-Z0-9]", "", plain(text))


def similar(a, b):
    """글자 2개씩 묶어 겹치는 비율이 높으면 같은 주제로 본다."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    if a == b:
        return True
    ga = {a[i:i + 2] for i in range(len(a) - 1)}
    gb = {b[i:i + 2] for i in range(len(b) - 1)}
    return len(ga & gb) / max(1, len(ga | gb)) >= 0.5


def history(queue):
    """이미 올렸거나 올라갈 게시물의 제목과 주제 요약 전부 (중복 검사용)."""
    items = []
    for p in load(PUBLISHED, []):
        items += [p.get("title"), p.get("topic")]
    for p in queue + load(EXAMPLES, []):
        items += [title_of(p), p.get("topic")]
    return list(dict.fromkeys(i for i in items if i))


def pick_theme(queue, today=None):
    """이번에 만들 게시물이 올라갈 날짜를 계산해서, 그때 맞는 이벤트나 요청 주제를 고른다."""
    data = load(EVENTS, {})
    today = today or datetime.datetime.now(KST).date()
    # 매일 1개씩 올라가니까, 대기열 뒤에 붙는 새 게시물은 (대기열 길이 + 1)일 뒤에 올라감
    post_day = today + datetime.timedelta(days=len(queue) + 1)
    used = {p.get("event") for p in load(PUBLISHED, []) + queue if p.get("event")}

    candidates = []
    for ev in data.get("events", []):
        for year in (post_day.year, post_day.year + 1):
            try:
                day = datetime.date.fromisoformat(
                    ev["date"] if len(ev["date"]) == 10 else f"{year}-{ev['date']}")
            except ValueError:
                continue
            key = f"{ev['name']} {day.year}"
            gap = (day - post_day).days
            if 0 <= gap <= EVENT_LEAD_DAYS and key not in used:
                candidates.append((gap, day, key, ev))
    if candidates:  # 여러 개 걸리면 가장 가까운 이벤트
        _, day, key, ev = min(candidates, key=lambda c: c[0])
        return key, (f"이 게시물은 {day.month}월 {day.day}일 {ev['name']} 즈음에 올라가. "
                     f"{ev['name']} 분위기를 자연스럽게 살려줘. {ev.get('hint', '')}")
    for req in data.get("requests", []):
        key = f"요청: {req['name']}"
        if key not in used:
            return key, f"이번 주제는 이걸로 해줘: {req['name']}. {req.get('hint', '')}"
    return None, ""


def next_number(queue):
    ids = [p["id"] for p in load(PUBLISHED, [])] + [p["id"] for p in queue]
    nums = [int(m.group()) for i in ids if (m := re.match(r"\d+", i))]
    return max(nums, default=0) + 1


# ---------- 안 쓰는 이미지 정리 ----------

def cleanup(queue):
    """대기열에 없는 게시물의 이미지(이미 올렸거나 지운 게시물)를 지운다."""
    keep = {p["id"] for p in queue}
    removed = 0
    for f in OUT.glob("*.jpg"):
        if f.stem.rsplit("_", 1)[0] not in keep:
            f.unlink()
            removed += 1
    if removed:
        print(f"안 쓰는 이미지 {removed}장 정리")


# ---------- Claude API ----------

TOOL = {
    "name": "submit_post",
    "description": "완성한 카드뉴스 게시물 하나를 제출한다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "description": "이 게시물의 주제를 한 줄로"},
            "slug": {"type": "string", "description": "주제를 로마자 2~4단어로, 소문자와 밑줄만 (예: deiteu_kos_molrae)"},
            "cover_title": {"type": "string"},
            "cover_sub": {"type": "string"},
            "items": {
                "type": "array",
                "minItems": 3,
                "maxItems": 5,
                "items": {
                    "type": "object",
                    "properties": {"head": {"type": "string"}, "body": {"type": "string"}},
                    "required": ["head", "body"],
                },
            },
            "ending_title": {"type": "string"},
            "ending_cta": {"type": "string"},
            "caption": {"type": "string"},
        },
        "required": ["topic", "slug", "cover_title", "cover_sub", "items",
                     "ending_title", "ending_cta", "caption"],
    },
}

SYSTEM = """너는 인스타그램 계정 @namja_sokmaeum('남자 속마음')의 카드뉴스 작가야.
20대 커플이 "이거 완전 우리 얘기"라며 애인한테 보내거나 친구를 태그하고 싶어지는 연애 공감 게시물을 만들어.
주제는 연애·커플 공감이면 뭐든 돼: 남자 속마음, 여자 속마음, 커플 테스트, 연애 초반과 지금 비교,
데이트, 기념일, 연애 중 말 번역 등. 계정 이름처럼 남자 시점이 기본이지만 매번 그럴 필요는 없어.

[문체]
- 반말 구어체. 20대가 카톡하듯 짧고 담백하게. 'ㅋㅋ'는 게시물 전체에서 1~2번만.
- 추상적인 말 말고 구체적인 장면과 행동으로 (예: "리뷰 사진까지 다 봄", "역에서 몇 분인지 지도로 확인함").
- 항목 head는 상황이나 하는 말, body는 그 속마음이나 반전.
- 따뜻하고 귀여운 톤. 여자를 비하하거나 남녀 갈등을 부추기는 내용, 외모·몸매 평가, 선정적인 내용, 술·도박, 실존 인물, 특정 회사·가게 이름은 쓰지 마 (빼빼로데이의 빼빼로처럼 기념일 이름에 들어간 건 괜찮아).

[형식] 줄바꿈은 \\n으로, 줄 수를 정확히 지켜. 글자 수는 공백 포함, 대괄호 제외.
- cover_title: 2~3줄, 한 줄 최대 10자. 핵심 단어 하나를 [대괄호]로 강조 (정확히 1번)
- cover_sub: 1줄, 최대 15자. 표지 아래 작은 공감 한마디
- items: 3~5개
  - head: 2줄, 한 줄 최대 9자. 강조는 [대괄호]로 최대 1번
  - body: 2줄, 한 줄 최대 20자. 강조 없음
- ending_title: 2줄, 한 줄 최대 10자. 강조 없음
- ending_cta: 1~2줄, 한 줄 최대 15자. 애인(남친·여친)한테 보내기, 댓글, 태그 중 하나로 유도. 강조 없음
- caption: 첫 줄은 후킹 문장, 둘째 줄은 공유 유도, 빈 줄 하나, 해시태그 4~5개 (#남자속마음 반드시 포함)
"""


JUDGE_TOOL = {
    "name": "judge",
    "description": "새 게시물 주제가 기존 목록과 겹치는지 판정한다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "duplicate": {"type": "boolean"},
            "same_as": {"type": "string", "description": "겹치는 기존 항목 (겹치지 않으면 빈 문자열)"},
            "reason": {"type": "string", "description": "한 줄 이유"},
        },
        "required": ["duplicate", "same_as", "reason"],
    },
}

JUDGE_SYSTEM = """너는 인스타 연애 공감 계정의 주제 중복 검사기야.
새 게시물이 기존 목록 중 하나와 사실상 같은 내용이면 duplicate=true.
- 같은 상황을 같은 각도로 다루면 중복이야. 단어만 바꾼 건 중복 (예: "데이트 코스 짤 때 남자가 몰래 하는 거" = "데이트 준비할 때 남친이 몰래 하는 것들").
- 소재가 같아도 각도가 확실히 다르면 중복 아님 (예: "선물 고르는 남자 머릿속" ≠ "선물 받았을 때 남자 반응").
- 애매하면 중복으로 판정해."""


def call_claude(messages, model=None, system=SYSTEM, tool=TOOL, max_tokens=1200):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        sys.exit("ANTHROPIC_API_KEY 시크릿이 필요해요.")
    body = json.dumps({
        "model": model or MODEL,
        "max_tokens": max_tokens,
        "system": system,
        "tools": [tool],
        "tool_choice": {"type": "tool", "name": tool["name"]},
        "messages": messages,
    }).encode()
    for attempt in range(4):
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=body, method="POST",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as res:
                data = json.loads(res.read())
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            if e.code in (429, 500, 502, 503, 529) and attempt < 3:
                print(f"Claude API {e.code}, {10 * (attempt + 1)}초 뒤 다시 시도")
                time.sleep(10 * (attempt + 1))
                continue
            sys.exit(f"Claude API 오류 {e.code}: {detail}")
    block = next(b for b in data["content"] if b["type"] == "tool_use")
    return block


# ---------- 게시물 조립과 검사 ----------

def build_post(d, number):
    slug = re.sub(r"[^a-z0-9_]", "", d["slug"].lower().replace(" ", "_"))[:40].strip("_") or "post"
    slides = [{"type": "cover", "title": d["cover_title"], "sub": d["cover_sub"]}]
    for i, it in enumerate(d["items"], 1):
        slides.append({"type": "item", "num": i, "head": it["head"], "body": it["body"]})
    slides.append({"type": "ending", "title": d["ending_title"], "cta": d["ending_cta"]})
    return {"id": f"{number:03d}_{slug}", "topic": d.get("topic", ""),
            "caption": d["caption"].strip(), "slides": slides}


def check(post, hist):
    """규칙에 안 맞는 이유를 모아서 돌려준다. 빈 목록이면 통과."""
    import make_cards as mc

    mw = mc.W - mc.MARGIN * 2
    errs = []
    slides = post["slides"]
    items = [s for s in slides if s["type"] == "item"]
    if not 3 <= len(items) <= 5:
        errs.append(f"항목은 3~5개여야 하는데 {len(items)}개예요.")

    # (이름, 글, 글꼴, 최대 너비, 최소 줄, 최대 줄, 강조 최소, 강조 최대)
    rules = [("cover_title", slides[0]["title"], mc.font("black", 92), mw, 2, 3, 1, 1),
             ("cover_sub", slides[0]["sub"], mc.font("regular", 36), mw, 1, 1, 0, 0)]
    for s in items:
        rules.append((f"{s['num']}번 head", s["head"], mc.font("bold", 64), mw, 2, 2, 0, 1))
        rules.append((f"{s['num']}번 body", s["body"], mc.font("regular", 40), mw, 2, 2, 0, 0))
    rules.append(("ending_title", slides[-1]["title"], mc.font("black", 78), mw, 2, 2, 0, 0))
    rules.append(("ending_cta", slides[-1]["cta"], mc.font("bold", 40), mw - 100, 1, 2, 0, 0))

    for name, text, f, width, lo, hi, hl_lo, hl_hi in rules:
        lines = text.split("\n")
        if not lo <= len(lines) <= hi:
            errs.append(f"{name}은(는) {lo}~{hi}줄이어야 하는데 {len(lines)}줄이에요: {text!r}")
        if any(not l.strip() for l in lines):
            errs.append(f"{name}에 빈 줄이 있어요: {text!r}")
        if text.count("[") != text.count("]") or re.search(r"\[[^\]]*\[|\][^\[]*\]", text):
            errs.append(f"{name}의 대괄호 짝이 안 맞아요: {text!r}")
        n_hl = len(re.findall(r"\[[^\]]+\]", text))
        if not hl_lo <= n_hl <= hl_hi:
            errs.append(f"{name}의 [강조]는 {hl_lo}~{hl_hi}번이어야 하는데 {n_hl}번이에요: {text!r}")
        for line in lines:
            if len(mc.wrap(mc.parse(line), f, width)) > 1:
                errs.append(f"{name}의 '{plain(line)}' 줄이 너무 길어서 화면을 넘어가요. 더 짧게.")

    cap = post["caption"]
    if "#남자속마음" not in cap:
        errs.append("caption에 #남자속마음 해시태그가 없어요.")
    if not 3 <= len(re.findall(r"#\S+", cap)) <= 6:
        errs.append("caption 해시태그는 4~5개로 해주세요.")
    if len(cap) > 300:
        errs.append("caption이 너무 길어요 (300자 이내).")

    # 1차 중복 검사 (공짜): 글자가 거의 같은 것만 걸러냄. 말만 바꾼 건 2차(judge_duplicate)에서
    title = title_of(post)
    mine = [t for t in (title, post.get("topic")) if t]
    dup = next(((m, h) for m in mine for h in hist if similar(m, h)), None)
    if dup:
        errs.append(f"'{dup[0]}'은(는) 이미 다룬 '{dup[1]}'와 겹쳐요. 완전히 다른 주제로.")
    return errs


def judge_duplicate(post, queue):
    """2차 중복 검사: 저렴한 모델에게 기존 전체 목록과 같은 주제인지 판정받는다."""
    entries = []
    for p in load(PUBLISHED, []):
        entries.append(p.get("title", "") + (f" ({p['topic']})" if p.get("topic") else ""))
    for p in queue + load(EXAMPLES, []):
        entries.append(title_of(p) + (f" ({p['topic']})" if p.get("topic") else ""))
    entries = list(dict.fromkeys(e for e in entries if e.strip()))
    if not entries:
        return None
    new = title_of(post) + (f" ({post['topic']})" if post.get("topic") else "")
    block = call_claude(
        [{"role": "user", "content": f"새 게시물: {new}\n\n기존 목록:\n" + "\n".join(f"- {e}" for e in entries)}],
        model=JUDGE_MODEL, system=JUDGE_SYSTEM, tool=JUDGE_TOOL, max_tokens=200)
    r = block["input"]
    print(f"중복 판정: {'겹침' if r.get('duplicate') else '안 겹침'} ({r.get('reason', '')})")
    if r.get("duplicate"):
        return f"'{title_of(post)}'은(는) 이미 다룬 '{r.get('same_as', '')}'와 사실상 같은 주제예요. 완전히 다른 주제로."
    return None


def render(post):
    import make_cards as mc

    OUT.mkdir(exist_ok=True)
    slides = post["slides"]
    for i, s in enumerate(slides, 1):
        img = mc.RENDER[s["type"]](s, i, len(slides))
        img.save(OUT / f"{post['id']}_{i:02d}.jpg", "JPEG", quality=95)
    print(f"이미지 {len(slides)}장 생성: {post['id']}")


def generate_one(queue):
    hist = history(queue)
    # 토큰 절약: id 빼고 공백 없이 압축, 이미 다룬 주제는 최근 것만
    examples = json.dumps([{k: v for k, v in p.items() if k not in ("id", "topic", "event")}
                           for p in load(EXAMPLES, [])],
                          ensure_ascii=False, separators=(",", ":"))
    done = " / ".join(hist[-HISTORY_IN_PROMPT * 2:])  # 제목+주제라서 2배
    event_key, theme = pick_theme(queue)
    if event_key:
        print(f"이번 게시물 주제: {event_key}")
    messages = [{"role": "user", "content": (
        f"기존 게시물 예시(말투와 구성을 이 결로):\n{examples}\n\n"
        f"이미 다룬 주제(겹치면 안 됨): {done}\n\n"
        f"{theme + chr(10) + chr(10) if theme else ''}"
        "새 게시물 하나를 만들어서 submit_post로 제출해.")}]
    number = next_number(queue)
    for attempt in range(1, MAX_TRIES + 1):
        block = call_claude(messages)
        try:
            post = build_post(block["input"], number)
            if event_key:
                post["event"] = event_key
            errs = check(post, hist)
        except (KeyError, TypeError) as e:
            errs = [f"필드가 빠졌거나 형식이 달라요: {e}"]
        if not errs:  # 형식이 다 맞을 때만 중복 판정 호출 (토큰 아끼기)
            dup = judge_duplicate(post, queue)
            if dup:
                errs = [dup]
        if not errs:
            print(f"생성 성공 ({attempt}번째 시도): {title_of(post)}")
            return post
        print(f"{attempt}번째 시도 탈락:\n  - " + "\n  - ".join(errs))
        messages += [
            {"role": "assistant", "content": [block]},
            {"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": block["id"], "is_error": True,
                "content": "규칙에 안 맞아서 탈락했어. 아래를 고쳐서 submit_post로 다시 제출해.\n- "
                           + "\n- ".join(errs)}]},
        ]
    sys.exit(f"{MAX_TRIES}번 시도했지만 규칙을 통과한 게시물을 못 만들었어요.")


def summary(posts):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    base = os.environ.get("IMAGE_BASE_URL")
    if not path or not posts:
        return
    lines = ["## 새로 만든 게시물 (마음에 안 들면 posts.json에서 지우거나 고치세요)", ""]
    for p in posts:
        lines += [f"### {p['id']} · {title_of(p)}", "", "```", p["caption"], "```", ""]
        if base:
            lines.append(" ".join(f'<img src="{base}/{p["id"]}_{i:02d}.jpg" width="180">'
                                  for i in range(1, len(p["slides"]) + 1)))
            lines.append("")
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def note_made(posts):
    """알림(notify.py)용: 이번 실행에서 만든 게시물 id. 실행마다 비워지는 RUNNER_TEMP에 남긴다."""
    temp = os.environ.get("RUNNER_TEMP")
    if temp and posts:
        Path(temp, "notify_made.json").write_text(json.dumps([p["id"] for p in posts]))


def need(queue):
    if MODE in ("generate", "render"):
        return True
    return MODE in ("publish", "publish_now") and len(queue) < QUEUE_MIN


def main():
    published = {p["id"] for p in load(PUBLISHED, [])}
    queue = [p for p in load(QUEUE, []) if p["id"] not in published]
    save(QUEUE, queue)

    if "--plan" in sys.argv:
        cleanup(queue)
        result = need(queue)
        print(f"대기 중인 게시물 {len(queue)}개 → 생성 필요: {result}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"need={'true' if result else 'false'}\n")
        return

    if MODE == "render":
        for p in queue:
            render(p)
        cleanup(queue)
        return

    count = 1 if MODE == "generate" else max(0, QUEUE_MIN - len(queue))
    made = []
    for _ in range(min(count, MAX_PER_RUN)):
        post = generate_one(queue)
        render(post)
        queue.append(post)
        save(QUEUE, queue)  # 하나 만들 때마다 저장 (중간에 실패해도 앞의 건 남게)
        made.append(post)
        note_made(made)
    cleanup(queue)
    summary(made)
    print(f"대기 중인 게시물 {len(queue)}개")


if __name__ == "__main__":
    main()
