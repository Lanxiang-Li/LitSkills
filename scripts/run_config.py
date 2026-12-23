"""run.sh 的帮手：从 config.yaml 的 run 一节读出无人值守会话用的设置。

    run_config.py <config.yaml>

输出两行：第一行是 Claude 设置文件的路径（没配就是空行），第二行是 max-turns（默认 150）。
"""
import os
import sys

try:
    import yaml
except ImportError:  # pragma: no cover - 没装 PyYAML 时按没配置处理
    yaml = None


def main():
    settings, max_turns = '', '150'
    if yaml is not None and len(sys.argv) > 1:
        try:
            with open(sys.argv[1], encoding='utf-8') as f:
                r = (yaml.safe_load(f) or {}).get('run') or {}
            settings = os.path.expanduser(str(r.get('settings_file') or '').strip())
            max_turns = str(int(r.get('max_turns') or 150))
        except (OSError, ValueError, TypeError):
            pass
    sys.stdout.write(settings + '\n' + max_turns + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
