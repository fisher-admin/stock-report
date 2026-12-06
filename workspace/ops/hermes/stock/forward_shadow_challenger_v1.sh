#!/bin/bash
# forward_shadow_challenger_v1 (Core7P P1 isolated challenger shadow, paper only).
# Research only: reads forward_shadow_v2 scores/decisions, causal overnight_v1 signals, and production price caches;
# writes ONLY factor_factory/data/forward_shadow/challenger_v1/ and commits only that path.
# Source of truth: ops/hermes/stock/, deployed by ops/hermes/deploy.py.
# Hermes jobs (weekdays; with no argument the mode follows Asia/Shanghai clock:
# < 0930 = premarket, 0930..1159 = cutoff, >= 1200 = evening):
#   23:55  forward_shadow_challenger_v1.sh evening    -> --today-session (after forward_shadow_v2 at 23:40)
#   08:42  forward_shadow_challenger_v1.sh premarket  -> --prev-session (backup after v2 premarket at 08:40)
#   09:36  forward_shadow_challenger_v1.sh cutoff     -> --prev-session (cutoff after v2 cutoff at 09:35; logs gap if past open)
# All runs are idempotent: a signal date already in decisions.jsonl is never re-decided.
set -uo pipefail
export TZ=Asia/Shanghai
export COPYFILE_DISABLE=1
export PYTHONDONTWRITEBYTECODE=1

DEFAULT_WS="/srv/hermes-stock/workspace"
[ -d "$DEFAULT_WS" ] || DEFAULT_WS="$HOME/.openclaw/workspace"
WS="${STOCK_SYSTEM_WORKSPACE_FORCE:-$DEFAULT_WS}"
DEFAULT_PY="/srv/hermes-stock/stock-system/venv/bin/python"
[ -x "$DEFAULT_PY" ] || DEFAULT_PY="$WS/.venv-stock/bin/python"
[ -x "$DEFAULT_PY" ] || DEFAULT_PY="$HOME/.openclaw/venv/bin/python"
PY="${STOCK_SYSTEM_PYTHON_FORCE:-$DEFAULT_PY}"
export STOCK_SYSTEM_WORKSPACE="$WS" OPENCLAW_WORKSPACE_DIR="$WS" AEGIS_WORKSPACE="$WS"

# Pin TODAY before waiting so midnight rollover during upstream wait never shifts --as-of
TODAY=$(date +%Y%m%d)
if [ -n "${1:-}" ]; then
  MODE="$1"
else
  HM=$((10#$(date +%H%M)))
  if [ "$HM" -lt 930 ]; then
    MODE=premarket
  elif [ "$HM" -lt 1200 ]; then
    MODE=cutoff
  else
    MODE=evening
  fi
fi
cd "$WS" || exit 2

case "$MODE" in
  evening)   ARGS=(--today-session --as-of "$TODAY") ;;
  premarket) ARGS=(--prev-session --as-of "$TODAY") ;;
  cutoff)    ARGS=(--prev-session --as-of "$TODAY") ;;
  *) echo "usage: forward_shadow_challenger_v1.sh [evening|premarket|cutoff]" >&2; exit 2 ;;
esac

# Never overlap zero_paid_daily, forward_shadow_v1, or forward_shadow_v2(_cutoff).(sh|py): they write upstream inputs.
proc_running() {
  local rc=0
  pgrep -f "$1" >/dev/null 2>&1 || rc=$?
  case "$rc" in
    0) return 0 ;;
    1) return 1 ;;
    *) return 2 ;;
  esac
}

WRITER_BUSY=1
MAX_ATTEMPTS=40
[ "$MODE" = "cutoff" ] && MAX_ATTEMPTS=6
for attempt in $(seq 1 "$MAX_ATTEMPTS"); do
  ALL_CLEAR=1
  for pat in 'zero_paid_daily\.py' 'factor_factory/scripts/forward_shadow\.py' 'forward_shadow_v2(_cutoff)?\.(sh|py)'; do
    rc=0
    proc_running "$pat" || rc=$?
    if [ "$rc" -eq 2 ]; then
      MSG="⚠️ 【Core7P-P1挑战者影子】$MODE 进程探测失败（pgrep 异常），终止本轮运行"
      echo "$MSG"
      echo "$MSG" >&2
      exit 2
    elif [ "$rc" -eq 0 ]; then
      ALL_CLEAR=0
    fi
  done
  if [ "$ALL_CLEAR" -eq 1 ]; then
    WRITER_BUSY=0
    break
  fi
  [ "$attempt" -lt "$MAX_ATTEMPTS" ] && sleep 30
done
if [ "$WRITER_BUSY" -ne 0 ] && [ "$MODE" != "cutoff" ]; then
  MSG="⚠️ 【Core7P-P1挑战者影子】$MODE 等待上游任务超时（20分钟），终止本轮运行"
  echo "$MSG"
  echo "$MSG" >&2
  exit 2
fi

OUT=$("$PY" "$WS/factor_factory/scripts/forward_shadow_challenger_v1.py" "${ARGS[@]}" 2>&1)
RC=$?
if [ "$RC" -ne 0 ]; then
  echo "⚠️ 【Core7P-P1挑战者影子】$MODE 运行失败 (退出码 $RC)"
  echo "$OUT" | grep -v -i warning | tail -n 4
  exit "$RC"
fi
LINE=$(printf '%s\n' "$OUT" | grep '^{' | head -n 1)
read -r D STATUS OFF OVN FIN < <(printf '%s' "$LINE" | "$PY" -c 'import json,sys
r=json.loads(sys.stdin.read() or "{}")
ob=r.get("official_books") or {}
off="all" if ob and all(ob.values()) else ("some" if any(ob.values()) else "none")
ovn="ovn" if r.get("overnight_signal_used") else "no_ovn"
print(r.get("signal_date","-"), r.get("status","unknown"), off, ovn, "ok" if r.get("fin_healthy", True) else "low")' 2>/dev/null)

MSG=""
case "$STATUS" in
  decided)
    if [ "$OFF" = "all" ]; then MSG="📘 【Core7P-P1挑战者影子】$D 已正式入账（隔夜避让=$OVN）"
    else MSG="⚠️ 【Core7P-P1挑战者影子】$D 已入账但非正式（official=$OFF，财务覆盖 $FIN），详见 challenger_v1/gaps.jsonl"; fi ;;
  gap_logged|kline_gate_failed) MSG="⚠️ 【Core7P-P1挑战者影子】$D 状态 $STATUS（已登记缺口，不回补）" ;;
  waiting_for_*)
    [ "$MODE" = "premarket" ] && [ "$((10#$(date +%H%M)))" -ge 840 ] && MSG="⏳ 【Core7P-P1挑战者影子】$D 仍在等待（$STATUS），09:36 兜底"
    ;;
  already_decided|not_a_session_today|before_inception) ;;
  *) MSG="⚠️ 【Core7P-P1挑战者影子】$D 状态: ${STATUS:-unknown}" ;;
esac

LEDGER=(factor_factory/data/forward_shadow/challenger_v1)
if [ -n "$(git status --porcelain -- "${LEDGER[@]}" 2>/dev/null)" ]; then
  COMMIT_OK=0
  for attempt in 1 2 3; do
    for _ in 1 2 3 4 5; do [ -e "$WS/.git/index.lock" ] || break; sleep 2; done
    if git add -- "${LEDGER[@]}" 2>/dev/null && git commit -q -m "chore(forward-shadow-challenger-v1): ${D:-unknown} $MODE" -- "${LEDGER[@]}" 2>/dev/null; then
      COMMIT_OK=1
      break
    fi
    [ "$attempt" -lt 3 ] && sleep 20
  done
  if [ "$COMMIT_OK" -ne 1 ]; then
    [ -n "${MSG:-}" ] && echo "$MSG"
    echo "⚠️ 【Core7P-P1挑战者影子】${D:-unknown} $MODE git 提交失败（已重试 3 次），challenger_v1 账本存在未提交改动"
    exit 3
  fi
fi
[ -n "${MSG:-}" ] && echo "$MSG"
exit 0
