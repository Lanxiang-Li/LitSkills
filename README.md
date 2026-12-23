# LitSkills

个人文献技能集。
<img width="1344" height="756" alt="image" src="https://github.com/user-attachments/assets/cf2b0b48-4b3b-4661-946c-9dd3518a1dd1" />

六大功能：

| 功能 | 什么时候 | 做什么 |
|---|---|---|
| **每日日报** | 每天 08:00 | 按你设的关键词搜新论文（PubMed、Europe PMC，直连的 bioRxiv、medRxiv、Research Square，arXiv），选必读和速览写成中文日报，推微信；同一篇只进一次 |
| **精读一篇论文** | 你说“精读这篇 + 题目 / DOI / 链接 / PDF” | 写通俗版精读（含逐个面板讲解每张主图）、画中文技术路线图、更新总表，推微信；归档到课题文件夹 |
| **查文献知识库** | 你问“我读过的文献里有没有讲 X 的” | 在精读和线索里检索，回答时指明哪一篇哪一节，分清“读过全文”和“只见过摘要” |
| **线索池** | 日报出完后自动 | 日报里和你课题相关的论文先进线索池，精读了才进总表；每周判定一遍、挑出最值得读的几篇 |
| **领域周报** | 每周六 20:00 | 检索上一周整个领域的新论文，选 5 篇逐篇讲，再汇总热点、技术趋势、研究空白与新方向，推微信 |
| **周日总结** | 每周日 20:00 | 各课题这周读了什么、启示新增了什么、下周建议；加“本周日报回顾”，推微信 |

它们的关系：**日报**每天报“出了什么新论文”，其中和课题相关的进**线索池**；**精读**把论文变成读过全文的笔记，留在课题文件夹里；课题文件夹本身就是**知识库**；**领域周报**看整个领域的动向，**周日总结**看自己这周读了什么。

## 安装

需要：

- **一个大模型 agent**。现成接好的入口是 [Claude Code](https://docs.claude.com/en/docs/claude-code/setup) 命令行（背后不一定是 Claude 的模型，见下面的“换别的模型”）；没有 Claude Code、用自己的 agent 的，看 [docs/own-agent.md](docs/own-agent.md)
- Linux（定时任务依赖 systemd 用户会话；没有的话只能在对话里手动用）
- Python 3.8 以上，加 `pip install pyyaml`
- 推微信要用 [Server酱 Turbo](https://sct.ftqq.com) 的 SendKey（免费版每天 5 条）

精读 PDF 另外用到：`poppler-utils`（`pdftotext`、`pdftoppm`、`pdfinfo`）、Chrome 或 Chromium、`pip install pillow`。

```bash
git clone https://github.com/Lanxiang-Li/LitSkills.git
cd LitSkills
bash install.sh --with-timers
```

`install.sh` 会检查依赖、由示例生成 `config.yaml`、把五个技能链接到 `~/.claude/skills/`、生成密钥文件的模板、安装定时任务。加 `--codex` 会同时链接到 Codex 的技能目录（没有实测）；`--uninstall` 卸载（`config.yaml` 和数据保留）。

装完可以运行 `bash scripts/selftest.sh` 自检：它会逐项报告依赖、配置、技能链接、各脚本能否启动、定时任务装没装。

然后改两处：

1. **`config.yaml`**：按文件开头的说明改 `projects`（你的课题）、`daily.topics`（日报的关键词）、`trends.groups`（领域周报的关键词组）。
2. **密钥文件**（默认 `~/.litskills/secrets.env`）：在里面填上 `SERVERCHAN_SENDKEY=…`。密钥只由推送脚本读入环境，不要放进仓库，也不要贴进对话。

## 上手

在 Claude Code 里直接说：

| 你说 | 发生什么 |
|---|---|
| “精读这篇 10.1038/…”（或链接、PDF 路径、题目） | 第一次会问你放在哪个课题，并建好课题文件夹；然后取全文、写精读、讲图、画路线图、更新总表、推微信 |
| “我读过的文献里有没有讲 X 的” | 在知识库里查，给出处 |
| “线索池里有什么 / L012 不相关 / 精读 L012” | 看线索池、改状态、转去精读 |
| “跑一期领域周报”“做一下周总结” | 手动跑一次（不想推送就加一句“只出样张”） |

课题文件夹是一个课题一个文件夹，也是这个课题的文献知识库：

```
<课题>/
├── 课题.md                  课题描述（一页以内），精读时判断“和课题有什么关系”的依据
├── 文献总表.md/.csv/.xlsx   由各篇精读生成，带标签一列
├── 启示汇总.md              各篇精读“对本课题的启示”的汇总
├── 线索池.md/.jsonl         日报里收进来的相关论文；状态：未判定 / 待读 / 已精读 / 不相关
├── papers/NNN_<短名>/       每篇精读：精读.md、原文.pdf、主图/图N.jpg、技术路线图.png、精读页.html
├── 周总结/                  每周日的总结
└── 主题笔记/                跨论文的综合笔记（可以自己建）
```

这些内容不会自动进入对话：查的时候用 `paper-knowledge`，精读新论文时技能会自动取出相关的已读精读。

## 定时任务

| 时间 | 任务 | 推送 |
|---|---|---|
| 每天 08:00 | 日报（`paper-daily`） | 1 条 |
| 每天 08:45 | 线索池同步：日报出完后，把和课题相关的论文并进线索池 | 不推送 |
| 周六 20:00 | 领域周报（`paper-trends`） | 1 条 |
| 周日 20:00 | 周日总结（`paper-weekly`）：各课题的精读周总结 + 本周日报回顾 | 1 条 |

时间和时区在 `config.yaml` 的 `schedule` 里改。真跑失败时会发一条微信提醒。日志在 `data/logs/`。手动跑并只预览不推送：`scripts/run.sh daily --dry-run`（`trends`、`weekly` 同理）。

无人值守的会话默认用 Claude Code 登录的那个模型，会消耗它的额度。要换成别的模型或供应商，在 `config.yaml` 的 `run.settings_file` 里指一份 Claude 设置文件。

## 它怎么工作

每个技能都是“脚本管事实，模型管判断”：

- **脚本管事实**：检索、去重、算篇数、读写文件、核对。周报和日报里出现的每一篇论文、每一个“N 篇”，都要能对上脚本的数据；`check` 子命令会拦下编造的论文、找不到出处的数字、缺字段的条目。
- **模型管判断**：打分、选篇、写讲解、写小结。模型自己的评价要标“（我的判断）”，研究空白要标“（推断）”并附上核实它的检索式。
- **无人值守时权限收紧**：定时任务起的会话只能跑单条 `python3` 命令，只能往 `data/` 和各课题的 `周总结/` 里写文件，改不了技能脚本和配置。

数据流、各文件的格式、从另装的 academic-digest 迁移的步骤见 [docs/architecture.md](docs/architecture.md)，设计上的取舍见 [docs/design.md](docs/design.md)。

| 技能 | 脚本 | 作用 |
|---|---|---|
| `paper-daily` | `daily.py` | `start` / `collect` 检索去重 / `show` / `check` 核对日报 / `push` / `seed` 迁移时记入以前推过的论文 |
| `paper-deepread` | `project.py` `resolve.py` `fetch_fulltext.py` `figures.py` `verify.py` `roadmap.py` `page.py` `ledger.py` `push.py` | 建文件夹、认论文、取全文、裁图讲图、核对、画路线图、生成精读页、生成总表、推送 |
| `paper-knowledge` | `kb.py` | `overview` 全貌、`search` 全文检索、`show` 读某篇的某几节、`related` 找相关的已读精读 |
| | `leads.py` | 线索池：`sync` 并入日报、`list`、`judge`、`recommend`、`mark-read`、`set` |
| `paper-trends` | `trends.py` | `collect` / `batch` + `score` 打分 / `shortlist` + `picks` 选篇 / `overview` / `stats` / `hotspots` / `gapcheck` / `check` / `finish` / `push` |
| `paper-weekly` | `weekly.py` | `start` / `digest` 取这一周日报的必读 / `check` / `push` |
| 共用 | `skills/_shared/lit.py` | 配置、Europe PMC 检索、微信发送 |
| | `scripts/run.sh` | 无人值守入口 |
| | `scripts/install-timers.sh` | 安装、更新、卸载定时任务 |

## 换别的模型、用自己的 agent

- **换模型**：Claude Code 只是入口，模型可以换。在 `config.yaml` 的 `run.settings_file` 里指一份 Claude Code 的设置文件，定时任务就用它背后的模型。模型要能读图、能写长篇中文。
- **用自己的 agent**：脚本、数据文件和哪个 agent 无关，可以直接复用；每个技能的 `SKILL.md` 是给大模型看的操作手册，交给你的模型照做即可，需要自己写的只有一个“让模型照着手册干活”的入口。步骤、需要的工具和要注意的地方见 [docs/own-agent.md](docs/own-agent.md)。
- **实测范围**：只在 Claude Code 命令行上测过（背后用过 Claude 和 GLM 两种模型）。Codex 和别的 agent 没有实测。

## 按自己的领域改

- **日报和周报的关键词**：都在 `config.yaml`。周报的检索式是 [Europe PMC](https://europepmc.org/searchsyntax) 的语法，只查题名和摘要（`TITLE:x OR ABSTRACT:x`）；用默认字段检索会搜到全文，噪声很大。
- **周报打分用的标签词表**：`skills/paper-trends/references/tags.json`，分方法、物种、主题三类。词表固定，逐周的“技术趋势”才可比，所以换成自己领域的词后再跑第一期。
- **精读和新论文匹配用的英汉词典**：`skills/paper-knowledge/references/lexicon.json`。新论文是英文、精读是中文，靠它把 `inflammaging` 和“炎症老化”对上。
- **周报的归档位置**：`config.yaml` 的 `trends.archive_dir`，可以指到课题文件夹里。

## 已知局限

- 只接了 Server酱 Turbo 文字通道：图片不进微信，主图在精读页（自包含的 HTML）里看；免费版每天 5 条。
- 期刊论文能不能读到全文、拿到 PDF，取决于它是不是开放获取：预印本多数可以，订阅期刊常常只能读到摘要。没有 PDF 就做不了逐面板的主图拆解，其余照常。
- 领域周报的“热点”来自关键词检索的一周样本，不是文献计量；“技术趋势”要累积四期左右才有对比；“研究空白”是推断。
- 日报和周报只查题名和摘要，摘要里没出现检索词的论文不会被检出；新文章入库有两三天延迟。
- 定时任务只在 Linux 的 systemd 用户会话上验证过；macOS 没有提供。

## 许可

MIT，见 [LICENSE](LICENSE)。

日报的版式（必读五要素加一行一条的速览）参考了 [tf1993614/academic-digest](https://github.com/tf1993614/academic-digest)（MIT）。数据来自 PubMed、Europe PMC、Crossref、OpenAlex、Semantic Scholar、bioRxiv、medRxiv、arXiv 的公开接口和 Research Square 的公开 RSS；推送用 Server酱 Turbo。下载的论文和图片只供个人阅读。
