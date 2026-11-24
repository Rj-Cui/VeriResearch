# VeriResearch 竞品与学术工具对比（抓取日 2026-11-24）

## 方法与标注口径

- **抓取通道**：本机网络对 `github.com` / `api.github.com` / `raw.githubusercontent.com` / huggingface / perplexity / elicit / scite 全部出现 fetch 失败或 403。实际可用通道为：`cdn.jsdelivr.net/gh/`（GitHub README 镜像）、`ungh.cc`（GitHub API 镜像，返回真实 stars/pushedAt）、`openai.com` / `help.openai.com` / `support.claude.com` / `moonshotai.github.io` / `metaso.cn` / `consensus.app` / `hn.algolia.com`。
- **符号约定**：✅ = 官方文档/README 明确写了 → 可验证事实；⚠ = 官方写了但是自评/启发式 → 官方宣称；❓ = 官方资料未提及（**不等于不存在**，只能说明"未承诺"）；— = 抓取失败，未核实。
- **时间戳**：stars/pushedAt 取自 ungh.cc，抓取时点 2026-11-24 前后。

## 已核实的一手资料清单（URL → 要点）

**生成类（开放）**

1. https://cdn.jsdelivr.net/gh/assafelovic/gpt-researcher@master/README.md → 自述"第一个开放 deep research agent"，产出带引用的 2000+ 词报告，聚合 20+ 来源，可导出 PDF/Word；自报 deep research ~5 分钟 / ~$0.4 一次。
2. https://ungh.cc/repos/assafelovic/gpt-researcher → 30,878 stars，pushedAt 2026-11-23。
3. https://cdn.jsdelivr.net/gh/stanford-oval/storm@main/README.md → STORM/Co-STORM 生成 Wikipedia 风格带引用长文；FreshWiki 100 篇；官网研究预览"70,000+ 人使用"（官方宣称）。
4. https://ungh.cc/repos/stanford-oval/storm → 31,941 stars，pushedAt 2025-09-30（近 14 个月无推送）。
5. https://cdn.jsdelivr.net/gh/langchain-ai/open_deep_research@main/README.md → 可配置多模型/多搜索/MCP 的深研 agent；自报 Deep Research Bench 总分 0.4344、排名第 6；自报默认配置跑完 100 题评测 $45.98 / 58M tokens。
6. https://ungh.cc/repos/langchain-ai/open_deep_research → 12,672 stars，pushedAt 2026-08-10。
7. https://ungh.cc/repos/dzhng/deep-research → 19,916 stars，官方描述"最简单的 deep research agent 实现"（**README 未读**，细节未核实）。
8. https://ungh.cc/repos/bytedance/deer-flow → 85,731 stars，官方描述为"long-horizon SuperAgent harness"（**README 未读**）。
9. https://ungh.cc/repos/jina-ai/node-DeepResearch → 5,248 stars，官方描述"持续搜索/读页/推理，直到找到答案或超出 token 预算"。

**商业产品（官方页）**

10. https://help.openai.com/en/articles/10500283-deep-research-in-chatgpt → 原文："All deep research outputs include citations or source links so you can verify the information"；报告页含 sources used + activity history；可导出 Markdown/Word/PDF；"Deleting the chat also deletes its associated deep research outputs"（无独立产物留存）。
11. https://openai.com/index/introducing-deep-research/ → 2025-02-02 发布（正文被截断，只取到标题/日期）。
12. https://support.claude.com/en/articles/11088861-use-research-on-claude → Research 是多轮递进搜索；需付费计划且必须开 web search；移动端只用 web 不用连接器、不能用本地 MCP 工具；**全页未提逐条引用核查**（❓）。
13. https://moonshotai.github.io/Kimi-Researcher/ → 官方：平均 23 步推理、单任务探索 200+ URL、单轨迹 70+ 次搜索；HLE Pass@1 26.9%、xbench-DeepSearch 69%；"All Kimi-Researcher results were evaluated using o3-mini"（裁判是 o3-mini）。
14. https://metaso.cn/ → 秘塔首页只抓到"没有广告，直达结果"与幻灯片/上传文件/API 入口；SPA，功能细节无法核实。
15. https://consensus.app/ → 只返回站点标题（SPA），未取得任何功能声明。

**学术评估 / 核查**

16. https://cdn.jsdelivr.net/gh/shmsw25/FActScore@main/README.md → 原子事实级事实精确率；默认知识源=Wikipedia 2023/04/01，建库约 8 小时（18GB）；自报约 $1 / 100 句；两种估计器 Pearson 0.99；发布的数据只覆盖人物 bio（prompt 为 "Tell me a bio of &lt;entity&gt;"）。
17. https://ungh.cc/repos/shmsw25/FActScore → 465 stars，pushedAt 2025-04-13。
18. https://cdn.jsdelivr.net/gh/princeton-nlp/ALCE@main/README.md → 引用质量评测 benchmark（ASQA/QAMPARI/ELI5），维度=fluency/correctness/citation quality；检索侧需自建 DPR/GTR 索引（约 31GB，建索引用 80GB GPU）。
19. https://ungh.cc/repos/princeton-nlp/ALCE → 532 stars，pushedAt 2024-10-09。
20. https://cdn.jsdelivr.net/gh/explodinggradients/ragas@main/README.md → RAG/LLM 应用的评估工具包（LLM-based + 传统指标 + 测试集生成），Apache-2.0，需自带数据集。
21. https://ungh.cc/repos/explodinggradients/ragas → 仓库已迁移为 `vibrantlabsai/ragas`，16,412 stars，pushedAt 2026-11-14。
22. https://cdn.jsdelivr.net/gh/amazon-science/RefChecker@main/README.md → claim 拆成 knowledge triplet，三态 Entailment/Neutral/Contradiction + 三种聚合规则；含"evidence localization"（embedding 余弦相似度对齐原文 span）；**自带 Limitations 章节**（triplet 抽取是抽样、localization 不稳、用外部搜索代理"clearly unprincipled"）。
23. https://ungh.cc/repos/amazon-science/RefChecker → 437 stars，pushedAt 2025-05-16。
24. https://cdn.jsdelivr.net/gh/Ayanami0730/deep_research_bench@main/README.md → DRB：100 个博士级任务/22 领域；两套指标 RACE（报告质量，LLM-as-judge）与 FACT（抽 statement-URL 对 → 去重 → 用 Jina 抓取 + LLM 判断来源是否支持 → citation accuracy / effective citations）；评测要 GPT-5.5 key + Jina key，榜单提交靠**邮件**；自报新裁判 GPT-5.5 与人类一致率 71.82% vs 人类间 68.78%。
25. https://ungh.cc/repos/Ayanami0730/deep_research_bench → 853 stars，pushedAt 2026-09-29。
26. https://ungh.cc/repos/vectara/hallucination-leaderboard → 3,329 stars；衡量"摘要短文档时产生幻觉"的榜单。
27. https://hn.algolia.com/api/v1/search?query=%22citation%20verification%22&tags=story → HN story 维度仅 1 条命中：OpenJuris（法律判例引文核查，垂直结构化库）。
28. https://hn.algolia.com/api/v1/search?query=deep%20research%20citations&tags=story → 两类用户抱怨：Gemini DR "引用同一批 SEO blogspam 列表"（Ask HN，17 评论）；某 Show HN 项目自称"每条 claim 标 [OK]/[??]/[NO]、附完整核查报告"（**作者自述，未审计**）。

## 对比表 A：报告生成类 + 商业 deep research

| 维度 | GPT Researcher | STORM/Co-STORM | Open Deep Research | ChatGPT Deep Research | Claude Research | Kimi-Researcher |
|---|---|---|---|---|---|---|
| 产品形态 | 开源框架 + CLI/前端 + MCP + Claude Skill | 开源库 + 研究预览站 | 开源 agent（LangGraph） | SaaS 内功能 | SaaS 内功能 | 闭源模型能力（产品内） |
| 核心产出 | 带引用报告（PDF/Word） | Wikipedia 风格长文 | 带引用报告 | 报告 + 来源列表 + 活动历史，可导出 MD/Word/PDF | 研究报告（对话内） | 答案/研究结果 |
| 是否保存来源快照 | ❓ | ❓（仅输出目录） | ❓ | ⚠ 无独立产物：删聊天即删输出 | ❓ | ❓ |
| claim 级核查 | ❓ | ❓ | ❓（评测才有） | ❓（只承诺"可点开来源自行核验"） | ❓ | ❓ |
| 引文-原文匹配 | ⚠ "source-track each resource" | ⚠ 引用列表 | ❓ | ⚠ 链接到原文，不做 quote 匹配 | ❓ | ⚠ 推理中被引用编号 [^n] |
| 数字/口径/时效检查 | ❓ | ❓ | ❓ | ❓ | ❓ | ❓ |
| writer≠judge | ❓ | ❓ | ❓ | ❓ | ❓ | ⚠ RL 中"交叉验证"是同一模型行为 |
| 开放性/本地优先 | ✅ Apache-2.0，可本地跑 | ✅ 开源可本地跑 | ✅ 开源可本地跑 | ❌ 闭源 SaaS | ❌ 闭源 SaaS | ❌ 闭源 |
| 目标用户 | 开发者/自建 | 写作者/研究者预写作 | 开发者/评测者 | 通用付费用户 | 通用付费用户 | 通用付费用户 |
| 自报成本/限制 | 自述"experimental…NOT a recommendation to use in academic or research papers" | 自述"cannot produce publication-ready articles" | 自报评测 100 题 $45.98 / 58M tokens | 有地区/计划限制 | 移动端功能阉割、不能用本地 MCP | 结果随工具波动（官方脚注） |

## 对比表 B：评估框架 / 核查工具

| 维度 | FActScore | ALCE | RAGAS | RefChecker | DeepResearch Bench (FACT) | Vectara LB |
|---|---|---|---|---|---|---|
| 形态 | Python 包/CLI | 研究代码+benchmark | 评估库 | 库+CLI+demo 站 | benchmark 榜单 | 榜单 |
| 核心产出 | 事实精确率分数 | citation quality 分数 | 指标分 | 三态标签 + 原文证据定位 | citation accuracy / effective citations | 幻觉率 |
| 核查粒度 | 原子事实 | 句子/引用 | 应用级指标 | knowledge triplet | statement-URL 对 | 文档摘要级 |
| 需要预置语料 | ✅ Wikipedia dump（可换） | ✅ DPR/GTR 索引 31GB | ✅ 自带数据集 | ⚠ 可给文档或 Google 检索 | ⚠ 需 Jina 抓取 | ✅ 文档 |
| 是否可复验（快照） | ⚠ 靠冻结 2023-04-01 dump | ❌ | ❌ | ❌ | ❌ 现场抓网页 | ❌ |
| 判定器 | ChatGPT / Inst-LLaMA+NPM | NLI + QA 模型 | LLM | LLM/NLI/AlignScore | LLM（GPT-5.4-mini） | LLM |
| 用户 | 研究者 | 研究者 | RAG 开发者 | 研究者 | 榜单提交者（邮件+API key） | 选模型的人 |
| 已知弱点（有出处） | 发布数据只覆盖人物 bio；需自带大型知识源/模型 | 检索基建极重 | 指标依赖 LLM | 自述 triplet 抽样、localization 不稳、外部搜索代理"unprincipled" | 提交摩擦大、不可复现（网页会变） | 只测摘要幻觉 |

## 三类玩家的产品边界

**1) 报告生成（GPT Researcher / STORM / Open DR / ChatGPT / Claude / Kimi）**
边界：把"研究报告"当交付物，把"引用"当可读性装饰和可信度信号。ChatGPT 的边界写得最清楚——承诺 citations + sources used + activity history + 三种导出格式，但**没有任何一句承诺逐条判定 claim 真伪**，也没有独立于会话的产物（删聊天即删输出）。STORM 自己承认写不出可直接发表的稿子，定位是"预写作"。GPT Researcher 的"降低偏差"策略写在免责声明里，是"抓更多站→取最常见"的启发式（官方宣称），不是证据方法。

**2) 评估框架（FActScore / ALCE / RAGAS / RefChecker / DRB）**
边界：它们回答"这个系统的整体分数是多少"，不回答"这一条 claim 对不对、证据在哪、明年还能不能查"。输入假设是"给我一份文档集或一个知识源"，而真实调研的输入是开放 web。输出是分数或榜单名次，不是可交付给客户/合规的证据物。DRB 的 FACT 是整个市场里最接近"claim-URL 支持性核查"的公开实现，但它的存在形态是**benchmark 提交通道**（邮件 + 临时 GPT-5.5 key + Jina key）。

**3) 核查工具（RefChecker 类 + 垂直产品）**
边界：RefChecker 是库，需要你自己提供 reference 文本或接 Google 检索；它把"claim 切分"和"证据定位"当研究问题而非产品承诺。垂直侧（OpenJuris：判例库）证明"citation verification"作为卖点成立，但依赖结构化权威库，不能平移到开放 web。

**市场结构结论**：需求侧已有清晰信号（HN 上"引用指向 blogspam"的抱怨、"要能导出 verified sources"的诉求），供给侧有三层但**没有一层同时交付「per-claim verdict + 原文 span + 不可变快照 + 可离线复验的 manifest」**。

## Q1. 通用 deep research 报告生成赛道，VeriResearch 有机会吗？

**没有机会——如果它还是"报告生成器"。有机会——如果计分维度换成"可核查性"，但那是另一条赛道。**

理由（全部挂一手数据）：
1. **供给已饱和且被 benchmark 定义**：gpt-researcher 30,878★、STORM 31,941★、deer-flow 85,731★、dzhng 19,916★、open_deep_research 12,672★（ungh.cc，2026-11-24）。DRB 已用 100 题/22 领域 + RACE 把"报告质量"标准化成可打分对象，LangChain 的 agent 自报第 6 名 0.4344——新进入者只能在同一个尺子上比模型预算。
2. **成本已无护城河**：GPT Researcher 自报 ~$0.4/次、~5 分钟；Open DR 自报默认配置跑完 100 题评测 $45.98。报告生成的边际成本接近零，差异化只能来自"生成之外的工序"。
3. **用户抱怨的痛点不在"生成得不够多"**：HN 上对 Gemini DR 的批评是"更长，但引用同一批 SEO blogspam"。这说明加长度、加引用数量都无效，有效的是"这条引用是否真的支持这句话"。
4. **"报告"是可替代品，"签字依据"不是**：OpenAI 已经在产品里给到 citations + sources + activity history + 三格式导出。VeriResearch 如果交付的是同样三件套 + 一篇更好看的报告，用户没有迁移理由；但 PROJECT.md 目标用户（行研/咨询/合规/对外发布）买的是"被追问时能拿出来的一串东西"。
5. **可守的位置只有一个**：把交付物从 `report.md` 换成 `report.md + claims.verified.jsonl + snapshots/ + manifest.json`，并把 KPI 定义成"每条 claim 有 V1–V3 证据的比例"和"引文匹配率"。这正好是现有产品的 ❓ 位（见对比表 A 的 claim 级核查/快照行全部为空）。

**结论**：不要在"报告质量"上竞争（那是模型能力 + 榜单排名的竞争）；把 VeriResearch 定义成"报告的审计附属物"，连带的报告只是证据包的视图。Q1 的答案取决于定位选择，不取决于技术。

## Q2. "可核查性"赛道的现有玩家、产品边界、真正空白

**现有玩家（三层，边界各不相同）**

- **生成方自带的追溯 UI**：ChatGPT（citations / sources used / activity history / MD-Word-PDF 导出）、Claude（多轮递进检索，文档未承诺核查）、Kimi（RL 训练侧能力，HLE 26.9% 等为官方宣称）。边界：**可追溯 ≠ 可核查**。它们能让你点开来源，但没有逐 claim 判定；产物与会话绑定（OpenAI 文档明确删聊天即删输出），第三方无法在几个月后复验同一份证据。
- **学术核查管线**：FActScore（原子事实 + Wikipedia）、ALCE（citation quality + 重检索基建）、RefChecker（triplet 三态 + 证据定位）、DRB FACT（statement-URL 支持性 + citation accuracy）。边界：**给系统打分，不给单篇报告出证据**；且都假设"文档集已给定"或"网页现在还在"。
- **垂直核查产品**：如 OpenJuris（法律判例库 + 引文核查，HN 自述）。边界：依赖结构化权威源，不能平移到开放 web 的市场/政策/竞品调研。

**真正的空白（我的判断，依据上面三层的"未覆盖交集"）**
1. **三件套同时落盘**：claim → verdict → source → **quote span** → **本地快照副本**，且快照带 hash 可离线重算。没有任何一层提供（DRB 抓网页但不存快照；RefChecker 只定位到 reference span 不存原文副本）。
2. **核查过程的可证明性**：现有产品无法向第三方证明"写作者 ≠ 核查者"。VeriResearch 的 writer/judge 分离 + 独立 run folder 是唯一能出具这个证明的形态。
3. **非语义检查**：FActScore/ALCE/RefChecker/FACT 全是"语义支持"判断，都不校验数字边界、单位、统计口径、published_at 时效。这正是 PROJECT.md v0.1.2 在做的事（数字 token 边界、单位校验、published_at），且在抓获的一手资料里**没有对标物**。
4. **对"别人生成的报告"做事后核查**：DRB 的 FACT 是最接近的公开实现，但形态是 benchmark 提交通道，不是可给客户用的工具；Kimi/GPT Researcher 输出的报告没有通用核查器可用。
5. **可交付格式**：市场供给是 report + sources list；缺"证据包"这种可交给合规/客户的产物（manifest + 逐条 verdict + 快照 + 覆盖率统计）。

**注意**：这是一个"我没搜到 ≠ 不存在"的结论。抓取通道受限（无 GitHub 搜索、无通用搜索引擎），只能保证"在能抓到的一手资料里，上述能力没有被任何一家承诺"。这一点在信息缺口里再列一次。

## Q3. 学术 claim-level attribution 做到什么程度？为什么没变成普通用户工具？

**已做到的程度（有出处）**
- **粒度**：从句子（SelfCheckGPT 类）→ 子句/原子事实（FActScore）→ knowledge triplet（RefChecker），并给出证据回到原文 span 的定位（RefChecker 的 embedding 余弦匹配）。
- **判定**：三态（Entailment/Neutral/Contradiction）+ 多种聚合规则（strict/soft/major）；ALCE 把生成质量拆成 fluency/correctness/citation quality 三个可自动评测的维度（评测脚本提供 `--citations`、`--claims_nli` 开关）；DRB 把"statement-URL 是否被支持"工程化，并定义 citation accuracy / effective citations 两个指标。
- **可靠性校准**：FActScore 两种估计器 Pearson 0.99；DRB 自报 GPT-5.5 裁判与人类一致率 71.82%，高于人类间一致率 68.78%。也就是说"自动判定 claim 支持性"在学术上被认为是**可以替代人工标注的测量手段**。

**为什么没变成普通用户工具（每条都有出处）**
1. **输入假设不同**：学术管线假设"给定语料"。FActScore 要 Wikipedia dump（18GB，建库约 8 小时）；ALCE 要自建 31GB 检索索引、建索引要 80GB GPU。普通用户的问题是"开放 web 上有没有这回事"，没有预置语料。
2. **输出物不同**：产出是分数，不是证据。用户要的是"这条对不对 + 证据在哪 + 明天还查得到吗"，学术产出是"这个系统 73.1 分"。分数无法签字，证据包可以。
3. **判定器不可审计**：RefChecker 自己列出三条硬伤——triplet 抽取本质是抽样、localization 反向映射不稳、用外部搜索代理模型记忆"clearly unprincipled"。这些是研究问题，产品不能把"研究问题"当 SLA 卖。
4. **没有"时间"维度**：评测量的是"此刻网页是否支持"。网页变了就无法复现。FActScore 的解法是把知识源冻结在 2023-04-01，但那只能对 Wikipedia 有效；开放 web 需要快照，而所有抓取管线（含 DRB 用 Jina 现场抓）都不存快照。
5. **维护曲线是断的**：pushedAt 显示学术仓库普遍停在 2024–2025（ALCE 2024-10、FActScore 2025-04、RefChecker 2025-05），而 agent 侧持续到 2026-11（gpt-researcher 2026-11-23、RAGAS 2026-11-14、deer-flow 2026-11-24）。学术工具没有产品化所需的迭代节奏与打包（FActScore 需 LLaMA-7B 权重 + spaCy 模型；ALCE 需 pyserini 0.21）。
6. **评测的买家不是使用者**：benchmark 的消费者是研究者和榜单提交者（DRB 提交要邮件 + 临时 GPT-5.5 key）。普通用户在 ChatGPT 里，不在 GitHub 上。

**一句话**：学术界把"claim 级判定"做成了**测量学**，产品要的是**取证学**。中间的差距不是算法，是"快照 + 产物 + 可复验 + 交付格式"。这也正是 VeriResearch 的位置。

## 对 VeriResearch 的可借鉴点

1. **claim 粒度照 FActScore，verdict 三态照 RefChecker**：原子事实切分 + `Entailment/Neutral/Contradiction`（对应 VeriResearch 的 supported/ambiguous/refuted，并保留 `not_found` 作为第四态），聚合用"任一 refuted 即降级"的 strict 规则——这条规则可写进 verification.md 当口径。
2. **span 证据必须精确匹配，不要学 RefChecker 的 embedding 近似**：RefChecker 用余弦相似度做 localization，且自述"反向映射不是 trivial"。VeriResearch 的 quote_match 若要作为可审计证据，就得是逐字 span + 偏移量，否则下游无法复验。
3. **把 DRB 的 FACT 两个指标直接变成产品 KPI**：citation accuracy（被正确支持的引用占比）与 effective citations（每条 claim 的有效引用数）——与 PROJECT.md 的"引文匹配率 ≥90%"是同一类口径，可在 manifest.json 里固定输出，未来若要做对外基准也现成。
4. **保留 OpenAI 已经教育好的界面语法**：report + sources used + activity history + MD/Word/PDF 导出。用户对这套结构已熟悉，VeriResearch 的证据包应在此基础上**叠加** claim 层与快照，而不是换一套交互（降低迁移成本、也降低"看不懂"的阻力）。
5. **借 RefChecker 的 Limitations 写法做自我披露**：在 verification.md 里固定输出"本次核查的不确定性"（如 not_found 数、来源独立性、单源 claim 占比、快照抓取失败数）。既有出处先例，也能防止把启发式当保证。

## 不可借鉴点

1. **STORM 的多视角提问→大纲→逐节生成**：为"写得像百科"优化，官方自述不能产出 publication-ready；它消耗在探索上的 token 与"每条 claim 有原文 quote"的目标正交。VeriResearch 的 plan→draft→verify 已够。
2. **GPT Researcher 的"多站抓取取最常见"作为真实性策略**：那是其免责声明里的启发式（官方宣称），不是核查；把"多源共识"当"事实"，会和"逐条 claim 有 quote"直接冲突（一个错但被转载 5 次的数字会被判真）。
3. **DRB/RACE 式的报告级 LLM-as-judge 打分当内部质量门**：它是"与人类标注对齐"的排名工具，无法定位到某一句话，也无法作为对客户的质量承诺；claim 级核查里 LLM 只是第二道复核，确定性检查（数字、quote、快照 hash）才是第一道。

## 信息缺口（想核实但没抓到）

1. **没有 GitHub 搜索通道**（api.github.com/github.com 均不通），只能按名单逐仓核实，**可能漏掉 2026 年新出现的项目/产品**；deer-flow、dzhng/deep-research、jina node-DeepResearch 只拿到官方 description，README 细节未核实。
2. **Perplexity / Elicit / scite / Consensus / HuggingFace 榜单抓取失败**：Perplexity 的 Deep Research 是否提供引用核查与导出、Elicit 的 evidence 面板、scite 的 citation statements 均**未核实**，本报告未对它们做任何功能断言。
3. **DRB 榜单具体分数**（各产品 citation accuracy）未取得，因而无法量化"业界引文准确率水位"。
4. **秘塔/Kimi 产品内是否保存来源快照**：SPA + 需登录，未核实。
5. **GPT Researcher / STORM 是否在磁盘保存原始网页快照**：README 未承诺，需读源码确认（若它们其实存了，"快照"差异点会削弱）。
6. **是否存在已商业化的"claim 级证据包"产品**：只有 HN Algolia 一条 query 的间接证据（"citation verification"在 story 维度命中 1 条），不足以证明不存在——这是本报告最大的判断风险点，建议由有搜索通道的人补一轮。
