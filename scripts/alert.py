"""无人值守任务失败时发一条微信提醒（真跑失败才发；样张模式不发）。

    alert.py <daily|trends|weekly> <退出码> <日志文件>

密钥只由这里从 config.yaml 指定的密钥文件载入环境，不打印。
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills' / '_shared'))
import lit  # noqa: E402

NAMES = {'daily': '日报', 'trends': '领域周报', 'weekly': '周日总结'}


def main():
    if len(sys.argv) < 4:
        return 2
    name, status, log = sys.argv[1], sys.argv[2], sys.argv[3]
    if lit.dry_requested() or name not in NAMES:
        return 0
    tail = ''
    try:
        lines = [ln for ln in open(log, encoding='utf-8', errors='replace').read().rstrip().split('\n') if ln.strip()]
        tail = ' '.join(ln for ln in lines[-6:] if not ln.startswith('{'))[-500:]
    except OSError:
        pass
    cfg = lit.common.load_config()
    res = lit.send('**%s** 这次没跑成（退出码 %s）。\n\n请回对话里说“重跑%s”，或先看日志：\n\n%s\n\n日志最后几行：\n\n%s' % (
        NAMES[name], status, NAMES[name], log, tail), '%s运行失败' % NAMES[name],
        secrets_file=(cfg.get('push') or {}).get('secrets_file'), dry=False)
    print('[alert] ' + ('已发提醒' if res.get('ok') else '提醒没发出去：%s' % res.get('error')))
    return 0 if res.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
