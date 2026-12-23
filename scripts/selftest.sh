#!/usr/bin/env bash
#
# 自检：装好之后跑一遍，确认依赖、配置、技能链接和各脚本都能启动。不联网检索，不推送。
#
#   bash scripts/selftest.sh
set -uo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cfg="$root/config.yaml"
skills_dir="${1:-$HOME/.claude/skills}"
ok=0
bad=0
say() { if [[ "$1" == ok ]]; then printf '  ✓ %s\n' "$2"; ok=$((ok + 1)); else printf '  ✗ %s\n' "$2"; bad=$((bad + 1)); fi; }

py="$(command -v python3 || true)"
if [[ -z "$py" ]]; then
  echo "✗ 找不到 python3"
  exit 1
fi

echo "== 依赖"
"$py" -c 'import yaml' 2>/dev/null && say ok "python3 + PyYAML" || say bad "PyYAML 没装（pip install pyyaml）"
"$py" -c 'import PIL' 2>/dev/null && say ok "Pillow（精读裁图要用）" || say bad "Pillow 没装（pip install pillow）——精读时裁不了主图"
for b in pdftotext pdftoppm pdfinfo; do
  command -v "$b" >/dev/null 2>&1 && say ok "$b" || say bad "$b 没装（apt install poppler-utils）——精读 PDF 要用"
done
if command -v google-chrome >/dev/null 2>&1 || command -v google-chrome-stable >/dev/null 2>&1 || command -v chromium >/dev/null 2>&1 || command -v chromium-browser >/dev/null 2>&1; then
  say ok "Chrome / Chromium（画路线图要用）"
else
  say bad "Chrome / Chromium 没装——画不了技术路线图"
fi
if command -v claude >/dev/null 2>&1; then
  say ok "claude（$(claude --version 2>/dev/null | head -1)）"
else
  say bad "claude 没装——定时任务跑不了"
fi

echo "== 配置"
if [[ -f "$cfg" ]]; then
  say ok "config.yaml 在 $cfg"
else
  say bad "没有 config.yaml：运行 bash install.sh 生成"
fi
info="$("$py" - "$cfg" <<'PY'
import os, sys
try:
    import yaml
    cfg = yaml.safe_load(open(sys.argv[1], encoding='utf-8')) or {}
except (OSError, ValueError) as e:
    print('ERR %s' % type(e).__name__)
    sys.exit(0)
ps = [p for p in (cfg.get('projects') or []) if isinstance(p, dict) and p.get('path')]
print('PROJECTS %d' % len(ps))
for p in ps:
    print('PROJECT %s|%s|%s' % (p.get('name') or '', os.path.expanduser(str(p['path'])), 'yes' if os.path.isdir(os.path.expanduser(str(p['path']))) else 'no'))
src = os.path.expanduser(str((cfg.get('push') or {}).get('secrets_file') or ''))
print('SECRETS %s|%s' % (src, 'yes' if src and os.path.isfile(src) else 'no'))
print('TOPICS %d' % len((cfg.get('daily') or {}).get('topics') or []))
print('TGROUPS %d' % len((cfg.get('trends') or {}).get('groups') or []))
print('LEADS %s|%d' % ((cfg.get('leads') or {}).get('source') or 'daily', len((cfg.get('leads') or {}).get('groups') or {})))
PY
)"
while IFS= read -r ln; do
  case "$ln" in
    ERR*) say bad "config.yaml 解析不了（${ln#ERR }）" ;;
    PROJECTS\ 0) say bad "config.yaml 的 projects 是空的" ;;
    PROJECT\ *) name="${ln#PROJECT }"; name="${name%%|*}"; rest="${ln#*|}"; path="${rest%|*}"; ex="${rest##*|}"
               [[ "$ex" == yes ]] && say ok "课题“$name”的文件夹存在" || say ok "课题“$name”的文件夹还没建（第一次精读时会自动建）" ;;
    SECRETS\ *) s="${ln#SECRETS }"; [[ "${s##*|}" == yes ]] && say ok "密钥文件存在（${s%|*}）" || say bad "密钥文件不存在（${s%|*}）：没有它推不了微信" ;;
    TOPICS\ 0) say bad "config.yaml 的 daily.topics 是空的：日报没有关键词" ;;
    TOPICS\ *) say ok "日报的主题：${ln#TOPICS } 个" ;;
    TGROUPS\ 0) say bad "config.yaml 的 trends.groups 是空的：领域周报没有关键词组" ;;
    TGROUPS\ *) say ok "领域周报的关键词组：${ln#TGROUPS } 个" ;;
    LEADS\ *) say ok "线索池的日报来源：${ln#LEADS }" ;;
  esac
done <<<"$info"

echo "== 技能链接（$skills_dir）"
for name in paper-daily paper-deepread paper-knowledge paper-trends paper-weekly; do
  target="$skills_dir/$name"
  if [[ -L "$target" && "$(readlink -f "$target")" == "$(readlink -f "$root/skills/$name")" ]]; then
    say ok "$name"
  else
    say bad "$name 没有链接到这个仓库（运行 bash install.sh）"
  fi
done

echo "== 各脚本能不能启动（不联网检索、不推送）"
S="$root/skills"
"$py" "$S/paper-deepread/scripts/project.py" list --config "$cfg" >/dev/null 2>&1 && say ok "paper-deepread：project.py list" || say bad "paper-deepread：project.py list 运行失败"
"$py" "$S/paper-knowledge/scripts/kb.py" overview --config "$cfg" >/dev/null 2>&1 && say ok "paper-knowledge：kb.py overview" || say bad "paper-knowledge：kb.py overview 运行失败"
"$py" "$S/paper-trends/scripts/trends.py" start --config "$cfg" >/dev/null 2>&1 && say ok "paper-trends：trends.py start" || say bad "paper-trends：trends.py start 运行失败"
"$py" "$S/paper-weekly/scripts/weekly.py" start --config "$cfg" >/dev/null 2>&1 && say ok "paper-weekly：weekly.py start" || say bad "paper-weekly：weekly.py start 运行失败"
if [[ -f "$S/paper-daily/scripts/daily.py" ]]; then
  "$py" "$S/paper-daily/scripts/daily.py" start --config "$cfg" >/dev/null 2>&1 && say ok "paper-daily：daily.py start" || say bad "paper-daily：daily.py start 运行失败"
fi

echo "== 定时任务"
if systemctl --user list-timers --all --no-pager 2>/dev/null | grep -q 'litskills-'; then
  say ok "已安装：$(systemctl --user list-timers --all --no-pager 2>/dev/null | awk '/litskills-/{print $NF}' | sed 's/\.service//; s/litskills-//' | tr '\n' ' ')"
else
  say bad "没有安装定时任务（bash install.sh --with-timers）"
fi

printf '\n通过 %d 项，有问题 %d 项。\n' "$ok" "$bad"
[[ "$bad" == 0 ]] || exit 1
