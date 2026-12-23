# 架构与数据格式

这份文档写给想改代码的人：各部分怎么接起来、文件长什么样、无人值守时发生了什么。只想用的话看 [README](../README.md) 就够。

## 一、数据怎么流

```
PubMed / Europe PMC                  ← 检索（只查题名和摘要；按入库日期取窗口）
bioRxiv / medRxiv / Research Square  ← 直连（当天挂出的当天收到；全量取回，在本地按词表筛）
arXiv                                ← 检索（限定的分类；接口不稳定）
        │
        ▼
  paper-daily  ──每期三个文件──▶  data/daily/<日期>/
        │                                   │
        │ 推微信                             │ leads.py sync（每天 08:45）
        ▼                                   ▼
      微信                        <课题>/线索池.jsonl（未判定）
                                            │  paper-weekly（周日）逐条判定、推荐 3 篇
                                            ▼
题目 / DOI / PDF ──▶ paper-deepread ──▶ <课题>/papers/NNN_*/精读.md ──▶ 文献总表.md、启示汇总.md
                                            │
                                            ├──▶ paper-knowledge：检索、读某一节、找相关的已读精读
                                            └──▶ paper-trends：周报里“和你课题的关系”

Europe PMC（关键词组、期刊、预印本）──▶ paper-trends ──▶ data/trends/weeks/<日期>/ ──▶ 归档的周报 + data/trends/tags.jsonl
```

课题文件夹（`config.yaml` 的 `projects`）是知识的存放处；`data/` 是各次运行的中间文件；`archive/` 只在兼容另装的 academic-digest 时用来存它的每一期。

## 二、每期日报的三个文件

日报、线索池、周日回顾三处共用这一个约定，目录是 `data/daily/<YYYY-MM-DD>/`：

**`candidates.json`** —— 脚本生成，候选池。

```json
{"schema_version": 1, "date": "2026-12-23", "timezone": "Asia/Shanghai", "lookback_days": {"pubmed": 2, "europepmc": 2, "arxiv": 4},
 "sources": {"pubmed": {"status": "ok", "count": 62}, "europepmc": {"status": "ok", "count": 69}, "arxiv": {"status": "failed", "count": 0, "error": "…"}},
 "candidate_count": 18,
 "papers": [{"id": "doi:10.…", "group": "G1", "source": "europepmc", "title": "…", "authors": "A, B, C, et al.", "venue": "…",
             "date": "2026-12-21", "indexed": "2026-12-22", "doi": "10.…", "pmid": "", "arxiv_id": "", "url": "https://doi.org/…",
             "abstract": "…", "abstract_missing": false, "tags": [], "is_preprint": false, "relevance": 7, "matched_terms": ["inflammaging"]}]}
```

`id` 的写法：`doi:<小写 DOI>`、`arxiv:<编号>`、`pmid:<PMID>`。`group` 是 `config.yaml` 里 `daily.topics` 的 `key`。窗口按**入库日期**取（运行日往前 `lookback_days` 天到当天）：按发表日期取会永远漏掉“那一期日期很早、刚入库”的论文。

同一篇论文只进一次日报：`daily.py` 在 `data/daily/state.sqlite3` 里记着进过候选池的编号。

**`selection.json`** —— 模型写的选篇结果，`check` 拿它对照日报正文。

```json
{"schema_version": 1, "date": "2026-12-23", "timezone": "Asia/Shanghai",
 "papers": [{"id": "doi:10.…", "group": "G1", "section": "must_read", "reason": "选它的理由",
             "fulltext": "abstract_only", "limitations_source": ["author", "model"]}]}
```

**`digest.md`** —— 日报正文，原样推到微信。必读每篇一个小节，含标签、摘要、研究流程、亮点及创新点、局限性、原文链接；速览一行一条。推送后同目录出现 `pushed.txt`，同一期不会重复推送。

## 三、课题文件夹

| 文件 | 谁写 | 说明 |
|---|---|---|
| `课题.md` | 用户（技能整理） | 课题描述，YAML 文件头带 `version`、`confirmed_at`；精读判断“和课题的关系”的依据 |
| `papers/NNN_<英文短名>/精读.md` | 模型（技能核对） | **唯一的事实来源**：YAML 文件头是总表的各列，正文十一个固定小节 |
| `文献总表.md/.csv/.xlsx`、`启示汇总.md` | `ledger.py` | 由各篇精读生成，不手工改 |
| `线索池.jsonl` / `线索池.md` | `leads.py` | 前者机器读写，后者给人看；每条有固定编号 `L001…` |
| `周总结/<日期>.md` | 模型 | 每个课题的周总结 |

精读文件头的字段：`id` `title` `zh_title` `doi` `link` `venue` `version` `kind` `type` `tags` `date` `oneliner` `novelty` `limitation` `insight` `borrow` `brief_version` `depth` `source_used`。写法见 `skills/paper-deepread/references/card-template.md`。

线索池一条记录：`id` `code` `doi` `pmid` `title` `venue` `date` `seen` `group` `url` `abstract` `digest`（日报里的中文介绍）`pushed` `section` `origin` `status`（未判定 / 待读 / 已精读 / 不相关）`paper` `reason` `recommend` `recommended_at` `read_at`。

## 四、配置一览（`config.yaml`）

| 段 | 作用 | 关键项 |
|---|---|---|
| `projects` | 课题：名称和文件夹路径 | 也可以给 `projects_root`，其下带 `课题.md` 的子文件夹都算课题 |
| `daily` | 日报 | `lookback_days`、`pool_max`、`must_read_max`、`quick_scan_max`、目标篇数（`must_read_target` `quick_scan_target` `total_target`）、`cover_each_topic`、`sources`（`pubmed` `europepmc` `arxiv`）、`arxiv_categories`、`topics[]`（`key` `label` `max_items` `terms` `exclude`，可选 `query` `pubmed_query` `arxiv_terms` `arxiv_query`，`pubmed` / `epmc` / `arxiv` 设为 false 关掉某个源，`max_selected`，`allow_must_read`） |
| `leads` | 线索池 | `source`（`daily` 或 `digest`）、`groups`（日报主题 → 课题）、`exclude_title_terms`、`exclude_terms` |
| `trends` | 领域周报 | `window_days`、`end_offset_days`、`batch_size`、`archive_dir`、`groups[]`（`key` `name` `query`，可选 `journals`、`preprint_servers`、`standalone`） |
| `run` | 无人值守会话 | `settings_file`（Claude 设置文件）、`max_turns` |
| `schedule` | 定时任务 | `timezone`、`daily`、`leads_sync`、`trends`、`weekly`（systemd 日历格式） |
| `push` | 推送 | `channel`（目前只有 `serverchan`）、`secrets_file` |

配置里的路径可以写 `~/…`。

## 五、无人值守：`scripts/run.sh`

```
run.sh <daily|trends|weekly> [--settings <设置文件>] [--dry-run]
```

1. 定好 PATH（systemd 不继承登录 shell 的 PATH）、加并发锁（`flock`，同一个任务不叠着跑）、日志写到 `data/logs/<名字>.log`。
2. 起一个无界面的 Claude Code 会话：`claude -p "/paper-<名字>" --permission-mode default --allowedTools "…"`。
   - Bash 只放行单条 `python3 …` 和 `ls …`；
   - 文件只能写进 `<仓库>/data/**` 和各课题的 `周总结/**`（权限规则里的路径要以 `//` 开头才是绝对路径）；
   - 技能文档里写明：无人值守时不写记忆文件，密钥只由 `push --secrets-file` 载入。
3. 会话按技能文档一步步跑脚本：检索、打分、选篇、写作、`check`、`push`。
4. 跑前跑后各算一次技能文件的校验和，被改动就在日志里警告。
5. 退出码不是 0 且不是样张模式时，`scripts/alert.py` 发一条微信提醒。

`--dry-run`（或环境变量 `LITSKILLS_DRY_RUN=1`）是样张模式：流程照走，发送脚本一律只预览。

`scripts/install-timers.sh` 生成四个用户级 systemd 定时任务；日报那个只在 `leads.source` 为 `daily` 时安装。

## 六、各处的 `check` 都拦什么

| 技能 | 核对 |
|---|---|
| 日报 | 题目逐字出自候选池且不重复；和 `selection.json` 一一对应，篇数、主题的搭配合规；必读五要素齐全；研究流程 3–6 个节点、每个不超过 16 字、逐字出自这一条的摘要或亮点；数字能在那篇论文的摘要里找到；链接一致；局限性的标注和 `limitations_source` 对得上；第一行日期、页脚（每个源、候选数、入选数、生成时间）；没有表格和像密钥的内容 |
| 精读 | 数字能在原文（全文文本或 PDF）里找到，标了“（看图）”的不核对；研究流程的节点出自精读；主图拆解的图号连续、每张图有流程行和面板条目、拿图注对照有没有漏面板 |
| 领域周报 | 入选论文、原文链接和检索数据一致；每篇字段齐全；流程节点出自这一条的文字；数字能在摘要或全文里找到；热点、趋势、空白里的“N 篇”是脚本给的数；空白标了“推断” |
| 周日总结 | 这周的新精读都写到了，引用的编号真实存在；“N 篇”“N 条”属实；本周推荐的线索都写进去了；日报回顾里必读一篇不漏、链接一致、篇数属实、缺存档的日期写明、每组有小结、小结和要点里的数字出自日报原文 |

退出码 3 表示有不合规的地方，列出来让模型改了重跑。

## 七、外部接口上踩过的坑

- **Europe PMC**：默认字段检索会搜到全文和主题词，必须写 `TITLE:x OR ABSTRACT:x`；很长的字段检索式会莫名只剩几条，拆成每个来源一条；预印本记录没有 `LANG` 字段；综述类期刊收录的是缩写名（如 `Nat Rev Immunol`）；会瞬时 503，脚本重试。排版 PDF 和单张图片从有些网络取是 403。
- **bioRxiv / medRxiv**：网站（取 PDF）对连续请求返回 429，所以每个论文最多请求一两次，取不到就请用户提供 PDF。日报用的是另一个东西——官方接口 `api.biorxiv.org/details/…`，没有检索功能，按日期区间分页返回全部记录（每页 30 条），要在本地筛；两次请求之间留 1 秒以上。
- **Research Square**：接口要申请令牌（`robots.txt` 也不让抓），日报用公开的 RSS（最近三天，带摘要）。
- **arXiv**：默认接口对过大的 `max_results` 返回 429，按主题小批量请求；失败时当天这一源记为失败，不影响其他源。
- **OpenAlex**：免费档有些筛选参数不可用。**Semantic Scholar**：匿名调用限流。
- **Server酱 Turbo**：单条消息上限 32768 字节（脚本按 30000 切）；消息页会把单个换行并成一段，段落之间要空一行；横向表格会超出手机屏幕；图片必须是公网地址，所以路线图用等宽文字树状图，主图放在自包含的精读页 HTML 里；免费版每天 5 条，内容只保留一天。

## 八、从另装的 academic-digest 迁移

线索池和周日回顾通过 `leads.source` 兼容另装的 [academic-digest](https://github.com/tf1993614/academic-digest)（它的每一期会被存档到 `archive/digest/<日期>/`）。要改用本仓库的日报：

1. 把 `config.yaml` 的 `daily.topics` 填上（主题的 `key` 要和 `leads.groups` 里用的一致）。
2. 把老日报已经推过的论文编号记进新日报的去重记录，切换那天不会重复推：从它的状态库导出编号（`doi:…`、`arxiv:…`、`pmid:…`，一行一个），运行 `python3 skills/paper-daily/scripts/daily.py seed --ids-file <文件>`。
3. 想让周日回顾接着算上老日报的存档，就把 `archive/digest/<日期>/` 里的文件夹挪到 `data/daily/` 下（三个文件同名，格式一致）。
4. `leads.source` 改成 `daily`，运行 `scripts/install-timers.sh`（会装上 `litskills-daily`），再停掉老日报的定时任务。

## 九、换机器

代码在仓库里，运行数据在 `data/`，知识在课题文件夹里。换机器时：克隆仓库、运行 `install.sh`、把 `config.yaml` 和课题文件夹拷过去、重新填密钥。各次运行的中间文件（`data/`）不带过去也可以，丢了只是历史周报的“前几期”统计要重新累积。
