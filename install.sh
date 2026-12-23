#!/usr/bin/env bash
#
# LitSkills 安装脚本。
#
#   bash install.sh                     检查依赖、生成 config.yaml、把技能链接到 Claude Code
#   bash install.sh --with-timers       同上，并安装定时任务（日报、线索池同步、领域周报、周日总结）
#   bash install.sh --codex             同时链接到 Codex 的技能目录 ~/.agents/skills
#   bash install.sh --uninstall         删除技能链接和定时任务（config.yaml 和 data/ 保留）
#
# 选项：
#   --skills-dir <目录>   技能链接放到哪里（默认 ~/.claude/skills；安装脚本自己测试时用）
#   --repo <目录>         LitSkills 仓库的位置（默认按本脚本所在位置推算）
#
# 定时任务只在装了 systemd 用户会话的 Linux 上可用（服务器、多数桌面发行版）。macOS 暂不提供。
set -uo pipefail

root=""
skills_dir=""
with_timers=0
codex=0
uninstall=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-timers) with_timers=1; shift ;;
    --codex) codex=1; shift ;;
    --uninstall) uninstall=1; shift ;;
    --skills-dir) skills_dir="${2:-}"; [[ $# -ge 2 ]] || { echo "--skills-dir 后面要跟目录" >&2; exit 2; }; shift 2 ;;
    --repo) root="${2:-}"; [[ $# -ge 2 ]] || { echo "--repo 后面要跟目录" >&2; exit 2; }; shift 2 ;;
    -h | --help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) printf '不认识的参数：%s（用 --help 看用法）\n' "$1" >&2; exit 2 ;;
  esac
done
[[ -n "$root" ]] || root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ -d "$root/skills/_shared" ]] || { printf '在 %s 里找不到 skills/_shared：请用 --repo 指到 LitSkills 仓库\n' "$root" >&2; exit 2; }
skills_dir="${skills_dir:-$HOME/.claude/skills}"
skills=(paper-daily paper-deepread paper-knowledge paper-trends paper-weekly)

link_skill() {  # link_skill <目标目录>
  local dest="$1" name target
  mkdir -p "$dest" 2>/dev/null || { printf "建不了目录 %s，跳过\n" "$dest"; return 0; }
  for name in "${skills[@]}"; do
    target="$dest/$name"
    if [[ -L "$target" ]]; then
      if [[ "$(readlink -f "$target")" == "$(readlink -f "$root/skills/$name")" ]]; then
        printf '  = %s -> %s（已链接）\n' "$target" "$root/skills/$name"
      else
        printf '  ! %s 链接到别处（%s），没有覆盖；要换成 LitSkills 的就先删掉它\n' "$target" "$(readlink "$target")"
      fi
    elif [[ -e "$target" ]]; then
      printf '  ! %s 已存在而且不是链接，没有覆盖\n' "$target"
    elif ln -s "$root/skills/$name" "$target" 2>/dev/null; then
      printf '  + %s -> %s\n' "$target" "$root/skills/$name"
    else
      printf '  ! 链接 %s 失败\n' "$target"
    fi
  done
}

unlink_skill() {  # unlink_skill <目标目录>
  local dest="$1" name target
  for name in "${skills[@]}"; do
    target="$dest/$name"
    if [[ -L "$target" && "$(readlink -f "$target")" == "$(readlink -f "$root/skills/$name")" ]]; then
      rm -f "$target"
      printf '  - 已删除链接 %s\n' "$target"
    fi
  done
}

if [[ "$uninstall" == 1 ]]; then
  echo "卸载 LitSkills："
  unlink_skill "$skills_dir"
  unlink_skill "$HOME/.agents/skills"
  if [[ -x "$root/scripts/install-timers.sh" ]]; then
    "$root/scripts/install-timers.sh" --remove
  fi
  echo "config.yaml、data/ 和各课题文件夹没有动。"
  exit 0
fi

echo "== 1. 依赖"
py="$(command -v python3 || true)"
miss=""
have() { command -v "$1" >/dev/null 2>&1; }
[[ -n "$py" ]] && echo "  ✓ python3（$py）" || { echo "  ✗ python3：必须安装 Python 3.8 以上"; miss="$miss python3"; }
if [[ -n "$py" ]]; then
  if "$py" -c 'import yaml' 2>/dev/null; then echo "  ✓ PyYAML"; else echo "  ✗ PyYAML：必须安装（pip install pyyaml）"; miss="$miss pyyaml"; fi
  if "$py" -c 'import PIL' 2>/dev/null; then echo "  ✓ Pillow"; else echo "  ○ Pillow 没装：精读时裁主图要用（pip install pillow）"; fi
fi
for b in pdftotext pdftoppm pdfinfo; do
  have "$b" && echo "  ✓ $b" || echo "  ○ $b 没装：精读 PDF 要用（apt install poppler-utils）"
done
if have google-chrome || have google-chrome-stable || have chromium || have chromium-browser; then
  echo "  ✓ Chrome / Chromium"
else
  echo "  ○ Chrome / Chromium 没装：精读时画技术路线图要用"
fi
if have claude; then
  echo "  ✓ claude（Claude Code 命令行，$(claude --version 2>/dev/null | head -1)）"
else
  echo "  ○ claude 没装：定时任务（日报、领域周报、周日总结）要用 Claude Code 命令行"
fi
if systemctl --user show-environment >/dev/null 2>&1 && have flock; then
  echo "  ✓ systemd 用户会话：可以装定时任务"
  systemd_ok=1
else
  echo "  ○ 没有 systemd 用户会话：装不了定时任务，只能在对话里手动用"
  systemd_ok=0
fi
if [[ -n "$miss" ]]; then
  printf '\n缺必须的依赖：%s。装好后重新运行本脚本。\n' "$miss" >&2
  exit 1
fi

echo "== 2. 配置"
if [[ -f "$root/config.yaml" ]]; then
  echo "  = 已有 config.yaml，没有覆盖"
else
  cp "$root/config.example.yaml" "$root/config.yaml"
  echo "  + 已从示例生成 config.yaml"
fi
"$py" - "$root/config.yaml" <<'PY'
import os, sys
try:
    import yaml
    cfg = yaml.safe_load(open(sys.argv[1], encoding='utf-8')) or {}
except (OSError, ValueError) as e:
    print('  ! config.yaml 读不了（%s），请检查格式' % type(e).__name__)
    sys.exit(0)
src = os.path.expanduser(str((cfg.get('push') or {}).get('secrets_file') or ''))
if src and not os.path.isfile(src):
    try:
        os.makedirs(os.path.dirname(src), exist_ok=True)
        fd = os.open(src, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write('# 推送密钥。只在这里填，不要贴进对话，也不要提交到仓库。\nSERVERCHAN_SENDKEY=在这里填你的SendKey\n')
        print('  + 已生成密钥文件的模板 %s：请在里面填上 Server酱 的 SendKey（免费版每天 5 条）' % src)
    except OSError as e:
        print('  ! 建不了密钥文件 %s（%s）' % (src, type(e).__name__))
elif src:
    print('  = 密钥文件已存在（%s）' % src)
else:
    print('  ! config.yaml 的 push.secrets_file 没有配置：不配置的话不能推微信')
ps = [p for p in (cfg.get('projects') or []) if isinstance(p, dict) and p.get('path')]
if not ps:
    print('  ! config.yaml 的 projects 还是空的：在 Claude Code 里说“精读这篇 …”时会问你放在哪个课题')
PY

echo "== 3. 技能链接"
link_skill "$skills_dir"
[[ "$codex" == 1 ]] && { echo "  Codex："; link_skill "$HOME/.agents/skills"; }

echo "== 4. 定时任务"
if [[ "$with_timers" == 1 ]]; then
  if [[ "${systemd_ok:-0}" == 1 ]]; then
    "$root/scripts/install-timers.sh"
  else
    echo "  跳过：这台机器没有 systemd 用户会话"
  fi
else
  echo "  没有安装（要装就运行 bash install.sh --with-timers，或直接运行 scripts/install-timers.sh）"
fi

cat <<TIP

== 接下来
1. 打开 $root/config.yaml，按开头的说明改三处：projects（你的课题）、daily.topics（日报的关键词）、trends.groups（领域周报的关键词组）。
2. 在密钥文件里填上 Server酱 的 SendKey（https://sct.ftqq.com ，免费版每天 5 条）。
3. 在 Claude Code 里直接说：
     “精读这篇 <DOI / 链接 / PDF / 标题>”        精读一篇论文，第一次会问你放在哪个课题
     “我读过的文献里有没有讲 X 的”               查知识库
     “跑一期领域周报”“做一下周总结”             手动跑周报和总结（不推送：scripts/run.sh <名字> --dry-run）
TIP
