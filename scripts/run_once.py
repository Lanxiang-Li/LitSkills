"""run.sh 用的包装：启动无界面会话，把客户端的 JSON 输出提炼成一行摘要写进日志，退出码原样传出。

客户端的标准输入接到 /dev/null：claude -p 一旦发现标准输入有内容就会把它当作提示词的一部分，
不能用管道或 heredoc 给它传包装脚本。
"""
import json
import subprocess
import sys


def main():
    log, cmd = sys.argv[1], sys.argv[2:]
    with open(log, 'a', encoding='utf-8') as f:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)
    lines = [ln for ln in open(log, encoding='utf-8', errors='replace').read().rstrip().split('\n') if ln.strip()]
    try:
        d = json.loads(lines[-1])
        with open(log, 'a', encoding='utf-8') as f:
            f.write('[result] 退出码 %s｜轮数 %s｜用时 %s 秒｜费用 %s｜结果：%s\n' % (
                r.returncode, d.get('num_turns'), (d.get('duration_ms') or 0) // 1000, d.get('total_cost_usd'),
                str(d.get('result') or '')[:400].replace('\n', ' ')))
    except (ValueError, OSError) as e:  # noqa: BLE001 - 日志写不下也不该掩盖客户端的退出码
        with open(log, 'a', encoding='utf-8') as f:
            f.write('[result] 退出码 %s（客户端输出不是 JSON：%s）\n' % (r.returncode, type(e).__name__))
    return r.returncode


if __name__ == '__main__':
    sys.exit(main())
