#!/usr/bin/env bash
#
# 安装（或更新）LitSkills 的用户级定时任务；加 --remove 卸载。
#
#   每天 08:00   litskills-daily        日报（run.sh daily）——只在 config.yaml 的 leads.source 为 daily 时安装
#   每天 08:45   litskills-leads-sync   等日报出完，把课题相关的候选并进线索池
#   周六 20:00   litskills-trends       领域进展周报（run.sh trends）
#   周日 20:00   litskills-weekly       周日总结（run.sh weekly）
#
# 任务文件写在 ~/.config/systemd/user/ 下（需要 Linux 的 systemd 用户会话）。换机器后在新机器上运行一次这个脚本即可。
# 时间和时区取 config.yaml 的 schedule 一节（不写就用上面的默认值，时区默认 Asia/Shanghai）。
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mode="${1:-install}"
dir="$HOME/.config/systemd/user"
mkdir -p "$dir"
units=(litskills-daily litskills-trends litskills-weekly litskills-leads-sync)

remove() {
  for u in "${units[@]}"; do
    systemctl --user disable --now "$u.timer" >/dev/null 2>&1 || true
    rm -f "$dir/$u.timer" "$dir/$u.service"
  done
  systemctl --user daemon-reload
  echo "已卸载 LitSkills 的定时任务。"
}

if [[ "$mode" == "--remove" ]]; then
  remove
  exit 0
fi

# systemd 不继承登录 shell 的 PATH：把 python3 和 claude 所在的目录写进任务。
py="$(command -v python3 || true)"
[[ -n "$py" ]] || { echo "找不到 python3：请先安装 Python 3。" >&2; exit 1; }
claude_bin="$(command -v claude || true)"
if [[ -z "$claude_bin" ]]; then
  claude_bin="$(for d in "$HOME"/.nvm/versions/node/*/bin "$HOME/.local/bin" /usr/local/bin /usr/bin; do
    [[ -x "$d/claude" ]] && echo "$d/claude"; done | sort -V | tail -1)"
fi
[[ -n "$claude_bin" ]] || { echo "找不到 claude 命令：无人值守的会话要用 Claude Code 命令行，请先安装并登录。" >&2; exit 1; }
path_line="PATH=$(dirname "$py"):$(dirname "$claude_bin"):/usr/local/bin:/usr/bin:/bin"
env_common=("Environment=$path_line" "Environment=HOME=$HOME" "Environment=PYTHONIOENCODING=utf-8" "Environment=LANG=en_US.UTF-8")

# 从 config.yaml 读时区、几个时间点和线索池的日报来源。
sched="$("$py" - "$root/config.yaml" <<'PY'
import sys
try:
    import yaml
    cfg = yaml.safe_load(open(sys.argv[1], encoding='utf-8')) or {}
except (OSError, ValueError):
    cfg = {}
s = cfg.get('schedule') or {}
src = (cfg.get('leads') or {}).get('source') or ('digest' if (cfg.get('leads') or {}).get('digest_repo') else 'daily')
print(s.get('timezone') or 'Asia/Shanghai')
for k in ('daily', 'leads_sync', 'trends', 'weekly'):
    print(s.get(k) or {'daily': '*-*-* 08:00:00', 'leads_sync': '*-*-* 08:45:00', 'trends': 'Sat *-*-* 20:00:00', 'weekly': 'Sun *-*-* 20:00:00'}[k])
print(src)
PY
)"
mapfile -t sv <<<"$sched"
tz="${sv[0]}"; t_daily="${sv[1]}"; t_sync="${sv[2]}"; t_trends="${sv[3]}"; t_weekly="${sv[4]}"; source="${sv[5]}"

unit() {  # unit <名字> <说明> <超时秒> <命令…>
  local name="$1" desc="$2" timeout="$3"; shift 3
  {
    echo "[Unit]"
    echo "Description=LitSkills: $desc"
    echo
    echo "[Service]"
    echo "Type=oneshot"
    echo "WorkingDirectory=$root"
    printf '%s\n' "${env_common[@]}"
    printf 'ExecStart='; printf '%q ' "$@"; echo
    echo "TimeoutStartSec=$timeout"
  } >"$dir/$name.service"
}

timer() {  # timer <名字> <说明> <OnCalendar>
  {
    echo "[Unit]"
    echo "Description=LitSkills: $2"
    echo
    echo "[Timer]"
    echo "OnCalendar=$3 $tz"
    echo "Persistent=true"
    echo
    echo "[Install]"
    echo "WantedBy=timers.target"
  } >"$dir/$1.timer"
}

want=(litskills-trends litskills-weekly litskills-leads-sync)
unit litskills-trends "field weekly report (paper-trends)" 7200 "$root/scripts/run.sh" trends
timer litskills-trends "field weekly report" "$t_trends"
unit litskills-weekly "Sunday summary (paper-weekly)" 5400 "$root/scripts/run.sh" weekly
timer litskills-weekly "Sunday summary" "$t_weekly"
unit litskills-leads-sync "sync lead pools after the daily digest" 7200 "$py" "$root/skills/paper-knowledge/scripts/leads.py" sync --wait-minutes 75
timer litskills-leads-sync "lead pool sync after the daily digest" "$t_sync"

if [[ "$source" == "daily" ]]; then
  unit litskills-daily "daily digest (paper-daily)" 5400 "$root/scripts/run.sh" daily
  timer litskills-daily "daily digest" "$t_daily"
  want+=(litskills-daily)
else
  rm -f "$dir/litskills-daily.timer" "$dir/litskills-daily.service"
fi

systemctl --user daemon-reload
for u in "${want[@]}"; do
  systemctl --user enable --now "$u.timer" >/dev/null 2>&1
done
echo "已安装 LitSkills 的定时任务（时区 $tz）："
systemctl --user list-timers --all --no-pager 'litskills-*' | cut -c1-150
if [[ "$source" != "daily" ]]; then
  echo "日报仍由另装的 academic-digest 负责（config.yaml 里 leads.source 为 digest），所以没有安装 litskills-daily。"
fi
