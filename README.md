# @namja_sokmaeum 자동 업로드

매일 밤 9시(한국 시간)에 cron-job.org가 GitHub Actions를 깨우면, 알아서 아래를 반복합니다.
(외부 호출이 실패한 날은 밤 11시 17분 GitHub 예약 실행이 백업으로 돌아요. 하루에 두 번 올라가지는 않아요.)

1. `posts.json` 대기열 맨 앞 게시물을 인스타그램에 캐러셀로 올림
2. 올린 게시물은 대기열에서 빼고, 이미지(`out/`)도 삭제
3. 대기열이 2개보다 적으면 Claude가 새 게시물을 만들어서 이미지까지 생성해 채워 넣음
   (주제는 남자 속마음, 여자 속마음, 커플 테스트 등 연애·커플 공감 전반)

새 게시물은 **올라가기 하루 이틀 전에 미리** 만들어져요. 그 사이에 확인하고, 마음에 안 들면 지우거나 고치면 됩니다.
아무것도 안 하면 그대로 올라가요.

```
generate.py      Claude로 다음 게시물 생성 → 규칙 검사 → 이미지 생성 → 대기열에 추가
make_cards.py    문구(posts.json) → 카드 이미지(out/*.jpg)
publish.mjs      대기열 맨 앞 게시물을 인스타그램 API로 업로드하고 대기열에서 제거
posts.json       올라갈 순서대로 쌓인 대기열 (자동 갱신)
published.json   이미 올린 게시물 기록 (자동 갱신, 주제 중복 확인에 사용)
examples.json    Claude가 말투를 따라 할 예시 게시물 (직접 고쳐도 됨)
events.json      기념일 달력과 만들어 달라고 할 주제 목록 (직접 고쳐도 됨)
notify.py        업로드 완료·새 게시물·실패·토큰 만료 임박을 디스코드/텔레그램으로 알림
IMPROVEMENTS.md  보완 계획
.github/workflows/publish.yml   매일 실행 스케줄
```

## 필요한 설정 (Settings → Secrets and variables → Actions)
| 종류 | 이름 | 내용 |
|---|---|---|
| Secret | `IG_TOKEN` | 인스타그램 액세스 토큰 (필수) |
| Secret | `IG_USER_ID` | 인스타 계정 ID (선택) |
| Secret | `ANTHROPIC_API_KEY` | Claude API 키 (필수, 새 게시물 만들 때) |
| Variable | `CLAUDE_MODEL` | (선택) 글 쓰는 모델, 기본값 `claude-sonnet-5-5` |
| Variable | `DEDUP_MODEL` | (선택) 중복 판정 모델, 기본값 `claude-haiku-5-5` |
| Variable | `QUEUE_MIN` | (선택) 미리 만들어 둘 게시물 수, 기본값 2 |
| Secret | `DISCORD_WEBHOOK_URL` | (선택) 디스코드 알림. 아래 '알림 설정' 참고 |
| Secret | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | (선택) 텔레그램 알림. 디스코드 대신 쓸 때 |
| Variable | `IG_TOKEN_EXPIRES` | (선택) 인스타 토큰 만료일 `YYYY-MM-DD`. 7일 전부터 알림에 경고 |

토큰·키는 채팅이나 코드에 붙여넣지 말고 Secrets에만 저장하세요.

## 다음 게시물 확인하고 고치기
- **미리 보기**: Actions에서 가장 최근 실행을 열면 Summary에 새로 만든 게시물 이미지가 보여요. 저장소의 `out/` 폴더에서도 볼 수 있어요.
- **빼기**: `posts.json`에서 그 게시물을 통째로 지우고 커밋 → 다음 실행 때 이미지도 정리되고 새 게시물로 채워져요.
- **문구 고치기**: `posts.json`에서 글을 고치고 커밋 → Actions에서 `render` 모드로 실행하면 이미지가 다시 만들어져요.

## 기념일 게시물과 주제 요청 (`events.json`)
- **`events`**: 날짜(`MM-DD`, 매년 반복)와 이름, 힌트. 새 게시물이 올라갈 날짜가 기념일 당일이나 그 2일 전 사이면
  그 기념일에 맞춘 게시물을 만들어요. 기념일마다 1년에 1번만 만들어요.
  설날·추석처럼 해마다 날짜가 바뀌는 날은 `"date": "2027-02-06"`처럼 연도까지 적으면 돼요.
- **`requests`**: 만들어 달라고 할 주제. 기념일이 없을 때 위에서부터 하나씩 써요 (한 번 쓴 건 다시 안 씀).
  ```json
  "requests": [
    {"name": "남친이 '배고파?' 물어볼 때 진짜 의미", "hint": "번역기 시리즈처럼"}
  ]
  ```

## 토큰(요금)
- 이미지는 `make_cards.py`가 그려서 토큰이 안 들어요. Claude는 글을 만들 때만 써요.
- 대기열이 모자랄 때만 호출해요. 게시물 1개당 보통 글 쓰기 1번(Sonnet) + 중복 판정 1번(Haiku).
- 규칙이나 중복에 걸리면 이유를 붙여 다시 써요 (최대 3번).

## 중복 검사 (2단계)
1. 글자가 거의 같은 제목·주제는 코드가 바로 걸러요 (토큰 0)
2. 통과하면 Haiku가 지금까지 올린·올릴 게시물 **전체 목록**과 비교해서, 말만 바꾼 같은 주제인지 판정해요
   (같은 소재라도 각도가 확실히 다르면 통과, 애매하면 중복 처리)

## 수동 실행 (Actions → 인스타 자동 업로드 → Run workflow)
- `check` : 토큰과 계정 연결 확인 (아무것도 안 올림)
- `dry_run` : 다음에 올라갈 게시물 확인
- `publish` : 1개 올리고 대기열 채우기 (매일 예약 실행이 하는 일). 마지막 업로드 후 18시간 안이면 건너뜀
- `publish_now` : 시간 제한 없이 지금 바로 1개 올리기
- `generate` : 새 게시물 1개만 만들기 (품질 확인용, 대기열 끝에 추가)
- `render` : `posts.json`을 고친 뒤 이미지 다시 만들기

## 정시 실행 설정 (cron-job.org, 처음 한 번만)
GitHub 예약 실행은 몇 시간씩 늦거나 아예 빠지는 날이 있어서, 정시 실행은 외부 서비스가 맡아요.

1. **GitHub 토큰 만들기**: GitHub 프로필 → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token
   - Resource owner: `namja-sokmaeum`
   - Repository access: Only select repositories → `autopost`
   - Permissions → Repository permissions → **Actions: Read and write** (이것 하나만)
   - 만료일을 달력에 적어두세요. 만료돼도 백업 예약 실행이 있어서 업로드가 멈추지는 않아요.
2. **cron-job.org에서 작업 만들기** (가입 후 Create cronjob)
   - URL: `https://api.github.com/repos/namja-sokmaeum/autopost/actions/workflows/publish.yml/dispatches`
   - 실행 시간: 매일 21:00, 시간대 Asia/Seoul
   - 고급 설정: 요청 방식 `POST`
   - 헤더 3개: `Accept: application/vnd.github+json` / `Authorization: Bearer (1번 토큰)` / `X-GitHub-Api-Version: 2022-11-28`
   - 요청 본문: `{"ref":"main","inputs":{"mode":"publish"}}`
   - 실패 시 알림 켜기
3. **테스트**: cron-job.org에서 테스트 실행 → GitHub Actions에 새 실행이 생기면 성공 (응답 코드 204)

## 알림 설정 (휴대폰으로 받기)
매 실행 끝에 `notify.py`가 이번에 일어난 일을 보내요. 디스코드나 텔레그램 중 **하나만** 설정하면 돼요.
- ✅ 업로드 완료: 제목, 인스타 링크, 남은 대기열 (매일 오던 이 메시지가 안 오면 뭔가 멈춘 것)
- 🆕 새 게시물 생성: 올라갈 날짜, 캡션, 카드 이미지, `posts.json` 수정 링크 → 여기서 바로 거부권 행사
- ❌ 실패: 모드, 그날 업로드 여부, 실행 로그 링크
- ⚠️ 토큰 만료 7일 전부터 위 메시지에 경고가 붙음 (`IG_TOKEN_EXPIRES` 변수 필요)

**디스코드** (가장 간단)
1. 나만 있는 서버를 하나 만들고, 채널 설정 → 연동 → 웹후크 → 새 웹후크 → 웹후크 URL 복사
2. 저장소 Secrets에 `DISCORD_WEBHOOK_URL`로 저장
3. 휴대폰 디스코드 앱에서 그 채널 알림을 '모든 메시지'로

**텔레그램**
1. 텔레그램에서 @BotFather → `/newbot` → 받은 토큰을 `TELEGRAM_BOT_TOKEN`으로 저장
2. 만든 봇에게 아무 메시지나 보낸 뒤 `https://api.telegram.org/bot(토큰)/getUpdates`를 열어 `chat.id` 숫자를 `TELEGRAM_CHAT_ID`로 저장

**토큰 만료일**: 인스타 로그인 방식 장기 토큰은 60일짜리예요. 발급받은 날 + 60일을 `IG_TOKEN_EXPIRES` 변수에 넣고, 토큰을 새로 받을 때마다 같이 바꿔주세요.

**토큰 갱신** (만료 경고가 오면, 만료되기 전에)
```bash
curl "https://graph.instagram.com/refresh_access_token?grant_type=ig_refresh_token&access_token=(현재 토큰)"
```
응답의 `access_token`을 `IG_TOKEN` 시크릿에 넣고, `IG_TOKEN_EXPIRES`를 오늘 + 60일로 바꾼 뒤 `check`로 확인.
이미 만료됐으면 갱신이 안 되니 Meta 앱 대시보드 → Instagram → API setup with Instagram business login에서 새로 발급.

**테스트**: Actions에서 `check` 모드로 실행하면 테스트 메시지와 토큰 남은 기간이 와요.

## 실패 메일
예약 실행이 실패하면 GitHub도 메일을 보내요. 메일이 안 오면
GitHub 오른쪽 위 프로필 → Settings → Notifications → Actions에서 실패 알림이 켜져 있는지 확인하세요.

## 로컬에서 작업할 때
봇이 매일 `posts.json`, `published.json`, `out/`을 커밋하므로 **작업 전에 꼭 `git pull`** 하세요.
