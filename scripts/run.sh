#!/usr/bin/env bash
#
# LitSkills 的无人值守入口。
#
#   run.sh <daily|trends|weekly> [--settings <Claude 设置文件>] [--dry-run]
#
#     daily    日报（paper-daily），每天 08:00
#     trends   领域进展周报（paper-trends），每周六 20:00
#     weekly   周日总结（paper-weekly），每周日 20:00
#
# --dry-run 是样张模式：整个流程照走，最后一步只预览不推送（环境变量 LITSKILLS_DRY_RUN=1，
# 发送脚本见到它一律不发送，不管模型有没有加 --dry-run）。
#
# --settings 指定 Claude Code 的设置文件（相当于 claude --settings <文件>），用来选模型或供应商；
# 不写就用 config.yaml 里 run.settings_file，再没有就用 Claude Code 默认登录的那个。
#
# 定时任务只需要这一条命令。这里处理好登录 shell 之外容易出错的事：仓库根目录、PATH、
# 并发锁、日志（data/logs/<名字>.log）、把客户端的退出码原样传出去；失败时发一条微信提醒。
#
# 无界面会话的权限是收紧的：Bash 只放行单条 python3 和 ls 命令；文件只能写进本仓库的 data/
# 和各课题的 周总结/ 文件夹。技能脚本、配置、精读文件它都改不了——要改请回到对话里改。
# 密钥不在这里加载：推送脚本用 --secrets-file 自己载入。
set -uo pipefail
umask 077

usage() {
  printf 'usage: run.sh <daily|trends|weekly> [--settings <Claude 设置文件>] [--dry-run]\n' >&2
  exit 2
}
name=""; settings_arg=""; dry=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) dry=1; shift ;;
    --settings) [[ $# -ge 2 ]] || usage; settings_arg="$2"; shift 2 ;;
    --settings=*) settings_arg="${1#--settings=}"; shift ;;
    -*) usage ;;
    *) [[ -z "$name" ]] || usage; name="$1"; shift ;;
  esac
done
case "$name" in
  daily | trends | weekly) ;;
  *) usage ;;
esac

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
log_dir="$root/data/logs"
mkdir -p "$log_dir" "$root/data" || exit 1
log="$log_dir/$name.log"

# systemd 和 cron 不继承登录 shell 的 PATH：到常见的安装位置找一下 python3 和 claude。
for d in "$HOME/miniconda3/bin" "$HOME/anaconda3/bin" /opt/conda/bin "$HOME/.local/bin" \
         "$(ls -d "$HOME"/.nvm/versions/node/*/bin 2>/dev/null | sort -V | tail -1)"; do
  [[ -n "$d" && -d "$d" ]] && export PATH="$d:$PATH"
done
python="$(command -v python3 || true)"

say() { printf '%s\n' "$*" | tee -a "$log"; }
say "=== $(date '+%Y-%m-%dT%H:%M:%S%z') run.sh $name dry=$dry pid=$$$"
command -v claude >/dev/null 2>&1 || { say '[fail] 找不到 claude 命令'; exit 1; }
command -v python3 >/dev/null 2>&1 || { say '[fail] 找不到 python3 命令'; exit 1; }

# 同一个任务不叠着跑：上一回还没结束就直接退出。
exec 9>"$root/data/$name.lock"
if command -v flock >/dev/null 2>&1; then
  flock -n 9 || { say "[skip] 上一次 $name 还在运行"; exit 0; }
fi

# 用哪份 Claude 设置：命令行给的优先，其次 config.yaml 的 run.settings_file；都没有就不带 --settings。
settings="$settings_arg"
if [[ -z "$settings" ]]; then
  info="$("$python" "$root/scripts/run_config.py" "$root/config.yaml" 2>/dev/null)"
  settings="${info%%$'\n'*}"
  [[ "$info" == *$'\n'* ]] && LITSKILLS_MAX_TURNS="${info#*$'\n'}"
fi
settings_arg=()
if [[ -n "$settings" ]]; then
  [[ -f "$settings" ]] || { say "[fail] 找不到 Claude 设置文件 $settings"; exit 1; }
  settings_arg=(--settings "$settings")
fi
say "[settings] ${settings:-（Claude Code 默认）}｜max-turns ${LITSKILLS_MAX_TURNS:-150}"
[[ "$dry" == 1 ]] && export LITSKILLS_DRY_RUN=1
cd "$root" || exit 1

# 可写的文件夹：本仓库的 data/，加上各课题的 周总结/（精读周总结要把每个课题的总结存在那里）。
writable=$("$python" - "$root" <<'PY'
import os, sys, yaml
root = sys.argv[1]
cfg = yaml.safe_load(open(os.path.join(root, 'config.yaml'), encoding='utf-8')) or {}
dirs = [os.path.join(root, 'data')]
for p in cfg.get('projects') or []:
    if isinstance(p, dict) and p.get('path'):
        dirs.append(os.path.join(p['path'], '周总结'))
print(','.join('Write(/%s/**),Edit(/%s/**)' % (d, d) for d in dirs))
PY
)
tools="Read,Bash(python3 *),Bash(ls *),$writable"

# 技能文件跑前跑后各算一次校验和：无界面会话不该改它们，改了要在日志里看出来。
sums="$root/data/.$name.sha256"
( cd "$root" && find skills scripts config.yaml -type f ! -name '*.pyc' ! -path '*/__pycache__/*' ! -path 'skills/_shared/_*' -print0 | sort -z | xargs -0 sha256sum ) >"$sums" 2>/dev/null

skill="paper-$name"
if [[ ${#settings_arg[@]} -gt 0 ]]; then
  cmd=(claude --settings "$settings" -p "/$skill")
else
  cmd=(claude -p "/$skill")
fi
cmd+=(--permission-mode default
  --allowedTools "$tools"
  --max-turns "${LITSKILLS_MAX_TURNS:-150}"
  --output-format json)
say "[cmd] ${cmd[*]}"

"$python" "$root/scripts/run_once.py" "$log" "${cmd[@]}" </dev/null
status=$?

if ! ( cd "$root" && sha256sum --quiet -c "$sums" >/dev/null 2>&1 ); then
  say "[warn] 这次运行期间，技能目录或配置里有文件被改动过（见 data/.$name.sha256）；请回对话里核对。"
fi
rm -f "$sums"
say "[run.sh] $(date '+%Y-%m-%dT%H:%M:%S%z') 退出码 $status"

# 真跑（不是样张）失败时发一条提醒，免得周报悄悄没来。
if [[ "$status" != 0 && "$dry" != 1 ]]; then
  "$python" "$root/scripts/alert.py" "$name" "$status" "$log" </dev/null || true
fi
exit $status
