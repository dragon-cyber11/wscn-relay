#!/usr/bin/env bash
# 릴레이를 끊김 없이 돌리는 틀. 두 저장소(wscn-relay, market-alert-relay)가 같은 파일을 쓴다.
#
#   run.sh relay <명령...>   "<명령> <초>" 를 10분씩 되풀이하고, 끝날 때 다음 실행으로 넘긴다
#   run.sh save              상태를 한 번 저장한다(잡이 취소될 때 마지막으로)
#
# [둘이 한 조] 한 실행에 똑같은 잡 두 개(SEAT 1, 2)를 띄운다. 먼저 자리를 잡은 쪽이 일하고 다른
#   쪽은 지켜본다. 일하던 쪽이 3분 넘게 조용하면 지켜보던 쪽이 이어받는다. 러너가 통째로 죽어도
#   깃허브는 50분 뒤에야 알아채기 때문이다(2026-12-25 에 실제로 겪음).
#
# [상태] 어디까지 보냈는지(STATE_DIR)를 바뀔 때마다 refs/relay/state 에 올린다. 늘 덮어써서 이력이
#   쌓이지 않는다. "내가 마지막으로 본 것 위에만" 덮어쓰므로 둘이 동시에 일하는 일은 없다.
#
# [이어달리기] 깃허브 잡은 6시간이 한계라 5시간 남짓마다 다음 실행으로 넘긴다. 예약(cron)은 몇
#   시간씩 밀려서 직접 걸어 둔다. 넘기는 시각은 지표가 나오는 정각·30분을 피해 20분·50분에 맞춘다.
#
# 필요한 환경변수: SEAT, GH_TOKEN
set -u

: "${RUNNER_TEMP:=/tmp}" "${GITHUB_RUN_ID:=local}" "${GITHUB_REPOSITORY:=}" "${SEAT:=1}"
export STATE_DIR="${STATE_DIR:-$RUNNER_TEMP/state}"
REF="${STATE_REF:-refs/relay/state}"
MAX_SECONDS="${MAX_SECONDS:-20400}"          # 길어도 5시간 40분. 잡 제한(355분)보다 짧아야 한다
SLOT="${SLOT:-1800}"                         # 끝나는 시각을 맞추는 간격(30분)
CHUNK="${CHUNK:-600}"                        # 이만큼 돌 때마다 새 코드를 반영한다
SAVE_EVERY="${SAVE_EVERY:-15}"
CHECK_EVERY="${CHECK_EVERY:-30}"
STALE="${STALE:-180}"                        # 이만큼 저장이 없으면 멎은 것으로 본다
NEW_RUNNER=75                                # 명령이 이 코드로 끝나면 이 러너를 버린다(IP 차단)

ME="$GITHUB_RUN_ID/$SEAT"
last="$RUNNER_TEMP/relay.last"               # 마지막으로 본 상태 커밋
mark="$RUNNER_TEMP/relay.saved"              # 마지막으로 저장한 시점
lost="$RUNNER_TEMP/relay.lost"               # 옆 잡이 이어받았으면 생긴다
pid="$RUNNER_TEMP/relay.pid"                 # 돌고 있는 명령
queued="$RUNNER_TEMP/relay.queued"           # 다음 실행을 걸었으면 생긴다

say() { echo "[$(date -u +%H:%M:%S)] $*"; }

# ---------------------------------------------------------------- 상태

look() {   # 저장된 상태를 내려받아 본다. 통신이 안 되면 1, 아직 없으면 2
  timeout 30 git fetch -q --no-write-fetch-head --depth 1 origin "+$REF:$REF" 2> /dev/null && return 0
  timeout 30 git ls-remote --exit-code origin "$REF" > /dev/null 2>&1
  [ $? -eq 2 ] && return 2
  return 1
}
owner() { git log -1 --format=%s "$REF"; }                        # "<실행 번호>/<자리> on|off"
age() { echo $(($(date +%s) - $(git log -1 --format=%ct "$REF"))); }

save() {   # STATE_DIR 를 커밋 하나로 만들어 덮어쓴다. $1: on(일하는 중) | off(내려놓음)
  (
    flock 9
    export GIT_INDEX_FILE="$RUNNER_TEMP/relay.index"
    rm -f "$GIT_INDEX_FILE"
    touch "$mark.new"
    git --work-tree="$STATE_DIR" add -A -f -- "$STATE_DIR" ':!*.tmp' ':!*cache*' || exit 1
    commit=$(git -c user.name=relay -c user.email=relay@users.noreply.github.com \
             commit-tree "$(git write-tree)" -m "$ME ${1:-on}") || exit 1
    if timeout 30 git push -q --force-with-lease="$REF:$(cat "$last")" origin "$commit:$REF" 2> /dev/null; then
      echo "$commit" > "$last"
      mv "$mark.new" "$mark"
      exit 0
    fi
    check_owner
    exit 1
  ) 9> "$RUNNER_TEMP/relay.lock"
}

check_owner() {   # 옆 잡이 이어받았으면 표시를 남긴다
  look || return
  git rev-parse "$REF" > "$last"
  case "$(owner)" in "$ME "*) ;; *) touch "$lost" ;; esac
}

take() {   # 이어받을 차례면 마지막 상태를 풀어 놓고 내 자리로 표시한다
  rm -rf "$STATE_DIR"
  mkdir -p "$STATE_DIR"
  look
  case $? in
    0)
      case "$(owner)" in "$GITHUB_RUN_ID/"*" on") silent || return 1 ;; esac
      git rev-parse "$REF" > "$last"
      git archive "$REF" | tar -x -C "$STATE_DIR" || return 1
      ;;
    2)                                       # 처음 한 번. main 에 있던 상태를 이어 쓴다
      : > "$last"
      cp .state/* "$STATE_DIR"/ 2> /dev/null
      ;;
    *) return 1 ;;
  esac
  save
}

silent() {   # 옆 잡이 멎었나
  [ "$(age)" -ge "$STALE" ] || return 1
  # 깃허브가 저장을 안 받아 주는 것일 수도 있다. 저장이 되는데도 조용할 때만 멎은 것으로 본다
  timeout 30 git push -q -f origin "$REF:$REF-check" 2> /dev/null || return 1
  sleep "$CHECK_EVERY"
  look && [ "$(age)" -ge "$STALE" ] || return 1
  say "::warning::옆 잡이 $(age)초째 멎어 있음 -> 이어받는다"
}

keep_saving() {
  local idle=0
  while sleep "$SAVE_EVERY"; do
    if [ -n "$(find "$STATE_DIR" -type f ! -name '*.tmp' ! -name '*cache*' -newer "$mark" -print -quit)" ]; then
      idle=0
      save
    else
      idle=$((idle + SAVE_EVERY))
      [ "$idle" -ge $((CHECK_EVERY * 2)) ] && check_owner
    fi
    if [ -e "$lost" ]; then
      say "옆 잡이 이어받았음 -> 지켜보는 쪽으로"
      kill "$(cat "$pid")" 2> /dev/null
      return
    fi
    if [ "$idle" -ge $((STALE * 2)) ]; then
      say "명령이 ${idle}초째 멎어 있음 -> 다시 띄운다"
      kill "$(cat "$pid")" 2> /dev/null
      idle=0
    fi
  done
}

# ---------------------------------------------------------------- 깃허브

next_run() {
  local try workflow api
  workflow=$(basename "${GITHUB_WORKFLOW_REF%@*}")
  api="repos/$GITHUB_REPOSITORY/actions/workflows/$workflow"
  for try in 1 2 3 4 5; do
    # 저장소에 60일 동안 커밋이 없으면 깃허브가 예약이 걸린 워크플로를 알아서 꺼 버린다. 그때만
    # 다시 켠다. 사람이 끈 것(disabled_manually)은 그대로 둔다
    [ "$(gh api "$api" -q .state)" = disabled_inactivity ] && gh api -X PUT "$api/enable"
    gh workflow run "$workflow" --ref main && { touch "$queued"; say "다음 실행을 걸어 둠"; return; }
    sleep $((try * 3))
  done
  say "다음 실행을 걸지 못함"
}

end_run() {   # 옆 잡의 러너가 죽어 있으면 이 실행이 안 끝나고, 그러면 다음 실행도 시작되지 않는다
  local run="repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
  gh api "$run/jobs" -q '.jobs[] | select(.status != "completed") | .name' | grep -v "($SEAT)" || return 0
  say "옆 잡이 끝나지 않음 -> 이 실행을 강제로 끝낸다"
  gh api -X POST "$run/force-cancel"
  sleep 60
}

# ---------------------------------------------------------------- 하는 일

work() {   # 시간이 다 되면 0, 옆 잡에 넘어갔으면 1, 이 러너를 버려야 하면 75
  local rc=0 left saver
  rm -f "$lost"
  keep_saving & saver=$!
  while :; do
    left=$((end - $(date +%s)))
    [ "$left" -le 0 ] && break
    # 끝나기 20분 전부터 다음 실행을 걸어 둔다. 그동안에도 하던 일은 계속한다
    [ "$left" -le $((CHUNK * 2)) ] && [ ! -e "$queued" ] && next_run &
    timeout 60 git fetch -q origin +main:refs/remotes/origin/main && git reset -q --hard origin/main
    "$@" $((left < CHUNK ? left : CHUNK)) &
    echo $! > "$pid"
    wait $!
    rc=$?
    [ -e "$lost" ] && { rc=1; break; }
    [ "$rc" = "$NEW_RUNNER" ] && break
    [ "$rc" = 0 ] || { say "이번 구간이 오류로 끝남(코드 $rc)"; sleep 10; }
    rc=0
  done
  { pkill -P "$saver"; kill "$saver"; wait "$saver"; } 2> /dev/null
  return $rc
}

relay() {
  local now end
  rm -f "$queued"
  now=$(date +%s)
  end=$(((now + MAX_SECONDS) / SLOT * SLOT - SLOT / 3))
  say "$ME: $(date -u -d "@$end" +%H:%M) 까지"
  while :; do
    if take; then
      say "일을 맡음"
      work "$@"
      case $? in
        0)
          save off || { sleep 3; save off; }
          [ -e "$queued" ] || next_run
          end_run
          return 0 ;;
        "$NEW_RUNNER")
          say "이 러너로는 받아 올 수 없음 -> 옆 잡이나 새 실행에 넘긴다"
          save off
          next_run
          return 0 ;;
      esac
    fi
    # 지켜보는 쪽은 1분 먼저 자리를 뜬다. 그래야 넘길 때 기다릴 일이 없다
    [ "$(date +%s)" -ge $((end - CHECK_EVERY * 2)) ] && return 0
    sleep "$CHECK_EVERY"
  done
}

main() {
  local what="${1:-}"
  shift
  case "$what" in
    relay) relay "$@" ;;
    save)
      [ -e "$mark" ] && [ ! -e "$lost" ] || return 0
      kill "$(cat "$pid")" 2> /dev/null && sleep 1
      save off ;;
    *) echo "사용법: run.sh relay <명령...> | save"; return 2 ;;
  esac
}

main "$@"; exit $?     # 도는 중에 이 파일이 새 버전으로 바뀌어도 안전하게 한 줄에서 끝낸다
