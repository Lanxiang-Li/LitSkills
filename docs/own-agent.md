# 用自己的 agent 接入

写给没有 Claude Code、但有自己的大模型或 agent 框架的人。先说结论：**脚本和数据文件与用哪个 agent 无关，可以直接复用；每个技能的 `SKILL.md` 是写给大模型看的操作手册，交给你的模型照做就行；需要你自己写的只有一个“让模型照着手册干活”的入口。**

这套东西只在 Claude Code 命令行上测过（背后用过 Claude 和 GLM 两种模型），别的 agent 都没有实测。下面是按结构整理的接入方法。

## 一、和 agent 无关的部分

**脚本**：Python 3.8 以上，只依赖 PyYAML。每个子命令的最后一行输出是 JSON。

| 技能 | 脚本 | 做什么 |
|---|---|---|
| 日报 | `skills/paper-daily/scripts/daily.py` | `start`、`collect`（检索六个来源、跨天去重、排候选池）、`show`（分页打印候选）、`check`（核对日报）、`push` |
| 精读 | `skills/paper-deepread/scripts/` 下的 `project.py` `resolve.py` `fetch_fulltext.py` `figures.py` `roadmap.py` `page.py` `ledger.py` `verify.py` `push.py` | 建文件夹、认论文、取全文、裁图、画路线图、生成精读页、生成总表、核对、推送 |
| 知识库 | `skills/paper-knowledge/scripts/kb.py`、`leads.py` | 检索、读某一篇的某几节、找相关的已读精读；线索池的读写 |
| 领域周报 | `skills/paper-trends/scripts/trends.py` | `collect`、`batch`、`score`、`shortlist`、`picks`、`overview`、`stats`、`hotspots`、`gapcheck`、`check`、`finish`、`push` |
| 周日总结 | `skills/paper-weekly/scripts/weekly.py` | `start`、`digest`、`check`、`push` |

**数据文件**：每期日报的三个文件、课题文件夹的结构、各处的 JSON 格式，都写在 [architecture.md](architecture.md) 里。你的 agent 只需要按这些格式读写。

**配置**：`config.yaml`，由 `config.example.yaml` 复制而来。

所有脚本都接受 `--config <路径>`；不写就用仓库根目录的 `config.yaml`。

## 二、需要一个 agent 的部分

读论文、读摘要、打分选篇、写日报、写精读、写周报和总结，这些由大模型做。`SKILL.md` 告诉它分几步走、每步调用哪个脚本、写的时候守什么规矩。脚本在关键处把关：论文必须在候选池里，数字必须能在原文里找到，缺字段不许推送。

## 三、你的 agent 要能做这些

| 能力 | 用在哪 | 没有的话 |
|---|---|---|
| 运行 `python3 …` 命令 | 每一步 | 用不了 |
| 读文本文件 | 读 `课题.md`、模板、脚本输出、论文全文 | 用不了 |
| 写文件、改文件 | 写 `selection.json`、日报、精读、周报 | 用不了 |
| 把图片交给模型看 | 精读的主图拆解（逐个面板讲图） | 精读的其余部分照常，主图拆解那一节写明没做 |
| 向用户提问 | 精读开始时问“放在哪个课题” | 无人值守时按“跳过”处理 |
| 长上下文、写长篇中文 | 精读一篇一万多字，周报几千字 | 能跑，但质量看模型 |

## 四、接入步骤

1. **装好脚本部分。** 克隆仓库，把 `config.example.yaml` 复制成 `config.yaml` 并按里面的注释改。`bash install.sh` 会检查依赖、生成密钥文件的模板；它往 Claude Code 的技能目录里建链接那一步，没有 Claude Code 的话忽略即可。

2. **决定什么时候加载哪份手册。** Claude Code 是靠每个 `SKILL.md` 开头的 `description` 自动触发的。用自己的 agent，这步由你定，比如：

   | 用户说 | 加载 |
   |---|---|
   | 精读这篇 + 题目 / DOI / 链接 / PDF | `skills/paper-deepread/SKILL.md` |
   | 我读过的文献里有没有讲 X 的；线索池 | `skills/paper-knowledge/SKILL.md` |
   | 跑一期领域周报；这周领域有什么新进展 | `skills/paper-trends/SKILL.md` |
   | 做一下周总结；这周我读了什么 | `skills/paper-weekly/SKILL.md` |
   | 跑一下日报 | `skills/paper-daily/SKILL.md` |

3. **把手册交给模型，并做两处替换。** 手册里的 `<本技能目录>` 换成这个技能目录的绝对路径。精读第 1 步提到的 `AskUserQuestion` 换成你的 agent 提问的方式；无人值守时按手册里写的“没有提问工具”处理。

4. **给模型工具。** 至少四个：运行命令、读文件、写文件、改文件。精读还需要能打开 PDF（脚本会把 PDF 转成文本和图片，模型读文本、看图片）。

5. **跑一个循环，直到模型不再调用工具。** 每一步把工具的输出原样交还给模型，不要替它总结。

6. **无人值守的任务改成调用你的入口。** `scripts/run.sh` 是给 Claude Code 用的；用你自己的调度器（cron、systemd）去调你的入口，参数是技能名。环境变量 `LITSKILLS_DRY_RUN=1` 表示只预览不推送。

## 五、权限要自己管

在 Claude Code 里，无人值守的会话被限制成：只能运行单条 `python3 …` 和 `ls …` 命令，只能往仓库的 `data/` 和各课题的 `周总结/` 里写文件。技能脚本、配置、精读文件它改不了。

换成自己的 agent，这个限制需要你自己做：在工具里只放行上面两类命令、限制可写的目录，或者把整个 agent 放进沙箱。不要让无人值守的会话拥有任意 shell 和任意写权限。手册里也写了“无人值守时不写记忆文件”，请让模型照做。

## 六、手册里和 Claude Code 有关的说法

| 手册里的说法 | 换成 |
|---|---|
| `<本技能目录>` | 技能目录的绝对路径 |
| `AskUserQuestion` | 你的 agent 的提问方式；没有就按“跳过” |
| “用看图工具看” | 把那张图片作为图像输入交给模型 |
| `/paper-daily` 这样的斜杠命令 | “加载这个技能的 `SKILL.md` 并照做” |
| “每次 Bash 调用都是新的 shell，`$S` 不保留” | 只是提醒模型把路径写全；你的工具如果能保留变量，可以不管 |
| `--secrets-file "<config.yaml 里 push.secrets_file 的路径>"` | 一样：从 `config.yaml` 里读出这个路径 |

## 七、最小的运行循环（示意）

下面只是示意，**没有在真实模型上跑过**，用你框架自带的工具调用机制更省事：

```python
import os, subprocess

def run(skill, user_message, dry_run=False, max_turns=60):
    skill_dir = os.path.abspath(f"skills/{skill}")
    with open(f"{skill_dir}/SKILL.md", encoding="utf-8") as f:
        instructions = f.read().replace("<本技能目录>", skill_dir)
    messages = [{"role": "system", "content": instructions},
                {"role": "user", "content": user_message}]
    if dry_run:
        os.environ["LITSKILLS_DRY_RUN"] = "1"
    for _ in range(max_turns):
        reply = model(messages, tools=[run_python, read_file, write_file, edit_file])   # 你的模型接口
        calls = tool_calls_of(reply)
        if not calls:
            return text_of(reply)                     # 模型不再调用工具，就是做完了
        messages.append(reply_as_message(reply))
        for name, args in calls:
            result = TOOLS[name](**args)              # 这里是权限检查该做的地方
            messages.append(tool_result(name, result))
    raise RuntimeError("轮数用完了还没做完")
```

`run_python` 只接受以 `python3 ` 开头的单条命令，返回标准输出和标准错误；`read_file` 返回文件内容；`write_file`、`edit_file` 限制在允许的目录里。

## 八、接的时候要注意的

- **脚本的最后一行是 JSON**，是给模型读的结构化结果。如果你的工具会截断长输出，请从末尾保留完整的最后一行。
- **核对不过就不要推送。** 各技能的 `check` 子命令退出码是 3 时列出了问题，让模型改完重跑，不要用强制推送绕过。
- **密钥不进对话。** 推送密钥只由推送脚本的 `--secrets-file` 参数读入，不要让模型去读密钥文件。
- **日报的三个文件是别的技能的输入。** 线索池和周日回顾读每期日报目录下的 `candidates.json`、`selection.json`、`digest.md`，文件名和字段要照 [architecture.md](architecture.md) 第二节来。
