# 模型评测

## 当前评测集

`strict-model-v3-100` 是用于开发和回归的 100 条严格模型评测集；另有一套独立的 `strict-model-v3-holdout-30` 留出集，不参与 Prompt、口径和重试逻辑调整，用于观察未见组合上的表现。holdout 共 30 条，覆盖 4 类意图、7 种指标、时间与地区/渠道组合筛选、日趋势和 2 条连续追问；它仍属于固定电商业务域，不等同开放域泛化评测。模型启用时，`workflow.plan_node` 优先调用受 `semantic.yaml` 枚举约束的结构化 Planner；模型未启用、输出非法或调用失败时才回退规则 Planner。结构化 Planner 返回 `clarification/unsupported` 时，规则 SQL 生成与执行阶段必须继续停止。

运行回归集：

```bash
python -m app.evaluation.run --suite regression --min-hit-rate 90
```

运行 holdout：

```bash
python -m app.evaluation.run --suite holdout --min-hit-rate 80 --output docs/evaluations/holdout-latest.json
```

两套题使用相同的严格模型路径、独立基准 SQL 和禁止规则回退约束，但不能把 holdout 的分数与回归集分数混在一起报告。另有不调用模型的 `scope` 套件，用于验证系统是否会正确澄清或拒答。

2026-11-10 在语义层重构后的 source hash 上，用 `deepseek/deepseek-v4.1-flash` 完成了一轮 30 条 holdout 在线评测：**答案 30/30、计划 28/30、SQL 执行率 100%、模型完成率 100%**。两条计划差异都是退款率题：答案被独立结果验收接受，但计划指标被记录为“退款单数”。这正说明 answer-first 与 plan-correct 必须分开报告。该结果只代表这次固定数据集、模型和网络条件下的快照，不是开放域准确率。报告见 [holdout JSON](evaluations/archive/holdout-2026-11-10-final.json)。

当前规则回归集 `strict-model-v3-103` 在历史 `strict-model-v3-100` 基础上新增 3 条无筛选标量销售用例，共 **103 条**。它覆盖固定种子的电商数据（2025-10-01 至 2026-02-28），包含时间窗口、地区、渠道、品类、销售额、商品销量、退款率、退款原因、退款金额、ROI、日趋势、组合筛选，并保留 11 条两轮连续追问链。完整模型回归轮的查询总轮次为 **114**；每个轮次可能包含 SQL 生成、有限修复和结果解读请求。

矩阵使用四个时间窗口：上个月（2026-01）、本月（2026-02）、近 30 天（2026-01-30 至 2026-02-28）、近 90 天（2025-12-01 至 2026-02-28）。地区覆盖华东、华南、华北、西南；渠道覆盖 App、MiniProgram、小程序、Web、Douyin、抖音；品类覆盖运动鞋服、食品饮料、数码家电、美妆个护。103 条用例的 ID、问题和独立基准 SQL 由 `app/nl2sql/evaluation.py` 生成，测试会验证 ID 唯一、基准可执行且结果非空。

## 范围判定与拒答

在召回和 SQL 生成之前，系统先判断请求是否属于当前只读电商分析范围。判定结果记录在 `outcome` 和 `plan.reason_code`：

- `clarification`：问题缺少明确指标或范围，混合了当前无法可靠计算的指标，或要求因果结论但只能先做数据拆解。
- `unsupported`：写操作、敏感字段、明显域外请求，或当前数据集没有对应业务域。
- `answered`：进入正常的 Schema 召回、SQL 生成和执行链路。

澄清和拒答在规划阶段直接终止，返回空意图、空指标、空 SQL 和空行集；系统不会为了填满计划而默认成“销售额”。因此评测可以区分“正确澄清”和“静默改成另一个问题”。

`scope-guard-v1` 包含 7 条用例：模糊经营问题、用户满意度、删除订单、修改退款金额、销售额下降原因、导出手机号、写 Python 代码。模糊和因果问题应澄清，写操作、敏感字段和域外问题应拒绝；所有用例都必须满足 `sql == ""` 且 `rows == []`。当前语义层快照为 **7/7 通过**，报告见 `python -m app.evaluation.run`（原报告未保留）。该套件是确定性规则回归，不是模型开放域理解评测。

## 自然语言、检索与 HTTP 压测

除了严格模型评测，项目保留三类可离线重复运行的证据：

### 规则链路结果等价

`rule-equivalence-v1` 不调用模型，而是把当前 103 条问题逐条送入离线规划、规则 SQL 生成、AST 门禁和只读执行，再复用独立基准 SQL 核对结果。11 条追问会先执行前置问题，再验证继承上下文。当前语义层快照为 **103/103**，说明离线回退路径的业务口径、聚合粒度和结果形状与基准一致；它不代表模型能力或开放域泛化。报告同时给出 `raw_case_count=103` 和题型族统计：历史 100 条由 **19 个业务题型族** 扩展而来，新增 3 条裸标量销售用例。当前报告见 [题型族统计 JSON](evaluations/rule-equivalence-v3-103.json)。

### 自然语言变体与真实执行

`natural-language-holdout-v1` 有 15 条独立问法，其中 8 条应回答、7 条应澄清。每个可回答用例同时检查范围判定、意图、指标、预期的 Schema 表和真实执行结果；澄清用例必须没有 SQL、没有数据行，且不保留默认指标。只有范围、意图、指标、指标列、时间范围、表召回和执行行都通过，才记为端到端通过。当前为 **15/15（8 个题型族）**，但它是确定性规则链路加固定 SQLite 的真实执行验证，不是在线模型准确率，也不能替代开放域语义 SQL 测试。报告见 `python -m app.evaluation.run`（原报告未保留）。

### 口语严格模型集（冻结）

早期 `colloquial-holdout-v2` 的 10/10 不能作为留出集证据：题目和“花多少钱 / 多少单 / 多少件 / 投放回报”等关键词是在同一轮修改中一起出现的，等于出题和修规则同步发生。该报告保留为开发调试记录，不再作为 README 的核心成绩。

新的 `colloquial-frozen-v3` 在检索裁剪、语义层修改前单独提交（commit `4a07624`），共 13 条：10 条有独立参考 SQL 的可回答题、3 条应澄清题。之后只在架构/检索/执行层做改动，没有针对该题集新增口语同义词。2026-11-10 在语义层重构后的 source hash 上，使用 `deepseek/deepseek-v4.1-flash`、默认“必需表路由”运行结果为 **答案 11/13（84.6%）、计划 9/13（69.2%）**，SQL 执行率和模型完成率均为 **69.2%**。仍有 2 条答案失败：一条退款率口语题被范围守卫错误拦成澄清；一条模糊退款题被错误放行并调用模型，而不是先澄清指标。另有 2 条答案正确但计划标签不通过，说明计划元数据仍可作为独立改进项。题目保持冻结，这些是语义层重构后的真实结果，不是改题或临时补关键词换来的分数。报告见 [冻结口语 JSON](evaluations/archive/colloquial-frozen-2026-11-10-final.json)。开发集旧报告只用于回归定位。

### 检索搜索与生成增益

`retrieval-ablation-v1` 在 12 条人工标注表级问法上比较 `lexical_only`、`semantic_only` 和默认的 `hybrid_0.56_0.44`。它衡量的是 **Schema 搜索**：

- **Top-1 accuracy**：返回的第一张表属于期望表集合的比例。
- **MRR**：期望表首次出现位置倒数的均值。
- **Full recall@4**：全部期望表都出现在前四位的比例。

当前 source hash 下的本地 IDF 报告为 Top-1 **91.7%**、MRR **0.9444**、完整表召回@3 和 @4 均为 **100%**（5 表小样本，Top-3 已饱和，适合回归不适合作为亮点）；2026-11-06 的 BGE + 本地 IDF 历史快照为 MRR **0.9583**。但该集合本身已有 top-1 失败：`哪个渠道贡献的收入最多？`返回 `customers, marketing_spend, orders, order_items`，订单表排第三。这个反例说明 91.7% 不能包装成“检索能稳定驱动 SQL 路由”。报告见 `python -m app.evaluation.run`（原报告未保留）。

### 40 表仿真 Schema 与关系闭包

`large-schema-retrieval-v1` 使用 40 张表（核心电商 5 表 + 仓储、物流、优惠券、财务、客服、埋点、采购、HR、审计等 35 张干扰表）和 12 条标注检索题。当前结果：

| 策略 | 平均估算 token | 全表召回 |
| --- | ---: | ---: |
| 全量 Schema | 911 | — |
| 本地混合检索 Top-4 | 106.8 | 66.7% |
| Top-4 + 外键图闭包（最多 10 表） | 266.0（完整 Prompt） | 91.7% |
| 接近相同 token 上限纯 Top-K | 250.2 | 91.7% |

Top-1 命中率为 100%，但 Top-4 仍漏掉多表连接所需的父表或子表，说明“检索命中主表”不等于“取得可执行 Schema”。闭包只从 Top-4 种子沿 benchmark 中显式声明的 24 条 synthetic foreign-key 边扩展，不按关键词补表、不注入 gold tables；上限固定为 10 表，以保证 Prompt 有界。40 张 synthetic 表强制使用本地 IDF，绝不写入用户的共享 Elasticsearch/Qdrant。未召回桥表时闭包不会凭空恢复，因此物流三表问题仍失败，整体为 91.7%。**接近相同 token 上限的纯 Top-K 也是 91.7%**，所以当前闭包只证明可复现和有界，不证明召回增益。该 benchmark 验证的是 Schema 选择和关系扩展，不代表 40 表上的 SQL 执行准确率，也没有接入生产数据库。报告见 [large-schema-v1.json](evaluations/large-schema-v1.json)。

为避免 5 张表在 top-4 下几乎全量进入 Prompt，当前默认 `ATLAS_RETRIEVAL_SUPPLEMENTS=0`：SQL 只用意图规划出的必需表。显式设为 `1` 时，只允许 **一张 top-1 且不在必需表中的检索补充表**进入 prompt；其余命中只作为 `/evidence` 证据。

同一份 `colloquial-frozen-v3` 的 A/B：

| 路由 | 通过 | 执行率 | 说明 |
| --- | ---: | ---: | --- |
| 必需表 only（默认） | 旧快照 7/13 | 61.5% | 没有检索补充表进入 SQL Prompt |
| 必需表 + top-1 补充 | 旧快照 7/13 | 61.5% | 逐题命中与必需表版本完全一致，未观察到生成增益 |

结论：在这套五表业务上，旧 A/B 没有观察到可测的生成增益，默认不进生成链路。该 A/B 是历史快照；当前检索搜索消融见 `python -m app.evaluation.run`（原报告未保留）。复现时分别设置 `ATLAS_RETRIEVAL_SUPPLEMENTS=0` 和 `1`。

### HTTP 冒烟压测

`python -m app.evaluation.loadtest` 对真实运行中的 FastAPI 服务发送有并发上限的查询请求。2026-11-06 的本机结果为 20 个请求、并发 4、20/20 成功，P50 55.7 ms、P95 158.6 ms、约 15.56 req/s。该轮关闭在线模型、使用规则 SQL 和固定种子 SQLite，只覆盖 HTTP 接入与只读查询，不代表模型调用延迟、连接池饱和、多实例调度或生产容量。报告见 `python -m app.evaluation.run`（原报告未保留）。

## 解读事实校验

严格评测除了核对 SQL 结果，还会独立检查模型解读是否符合确定性摘要：

- 解读中的数值必须能对应摘要中的指标、样本行、排名或趋势值；日期格式不会被当成数值。
- 若存在排名，非榜首不能被描述为“最高 / 第一 / 榜首 / 领先”。
- 若存在趋势，出现的趋势方向不能与摘要的 `change_pct` 相反。
- 校验不通过时，生产链路替换为确定性摘要并记录 `narrative_validation`；严格评测直接判失败。

这套检查能拦截数字幻觉和明显的排名、方向错误，但不能替代人工判断复杂的业务因果和语义表达。它是事实一致性下限，不是“解读完全正确”的证明。

## 严格链路与自愈

每轮通过 Schema 召回、规划、模型 SQL 生成、AST 门禁、只读执行、模型修复和模型结果解读。评测固定使用 `allow_rule_fallback=False`，规则 SQL 和确定性摘要不能替模型通过。

当前自愈机制分为三层：

- **模型生成层**：对支持该参数的模型关闭 thinking，避免思考内容占满输出预算后 `content` 为空；首次空 SQL 会触发一次模型重试。
- **SQL 执行层**：SQL 语法、未知字段、危险语句和执行错误进入模型修复；修复仍受 `MAX_REPAIR_ATTEMPTS` 限制。全为空的聚合结果也会作为异常进入修复。
- **结果与解读层**：模型 SQL 执行成功后，用独立基准核对结果行数、维度集合、数值、排序和业务口径；解读流截断、为空或中断时最多重试一次，仍失败才在生产链路回退摘要，严格评测判失败。语义错误目前只能被评测发现，不能由通用运行时凭空推导出正确数值。

因此，“自愈”不能保证任意 SQL 语义都被修好。它可以修复有明确错误信号的 SQL；对于“能执行但算错了”的查询，必须依靠业务约束、独立验收器或模型二次审查。100 条评测的意义就是把这两类失败分开记录，而不是把规则结果伪装成模型成功。

## 判分规则

结果验收使用评测器内独立维护的只读标准 SQL，**不调用运行时规则 SQL 生成器**。标准查询只用于核对模型结果，不代替模型作答。验收检查：

- 完整行数、维度集合和唯一性。
- 每个分组的数值，绝对误差不超过 0.01；拒绝空值、布尔值和非有限数值。
- 题目要求的降序或日期升序。
- 中文和英文业务列别名，以及常见渠道别名。
- 可构建非空 grounded digest，且模型确实完成非空结果解读。
- 模型解读通过 `deterministic-digest-grounding-v1` 数值、排名和趋势方向校验。

业务口径明确为：销售额和客单价只统计 `status='paid'`；订单主表品类销售额不能替代商品行品类销量；退款率为退款申请单数除以全部订单数；ROI 为已支付销售额除以投放花费，两张表先分别聚合再计算。

连续追问会先执行并验收前置问题，再把真实计划和上下文传给下一轮；前置问题失败时整条追问链失败。耗时和尝试次数包含前置轮次。

## 结果记录

2026-11-10 在语义层重构后的 source hash 上，用 3 个隔离进程和 `deepseek/deepseek-v4.1-flash` 重跑 100 条回归：**答案 100/100、计划 94/100**，SQL 执行率、模型完成率均为 100%；运行时自愈触发 2 条，全部成功。当前报告见 `regression` 历史报告（已从精简归档移出，可用 `python -m app.evaluation.run --suite regression` 重跑）。该回归集的独立单位仍不是 100：矩阵按时间/筛选扩展出 **19 个业务题型族**，题型族全通过率也是 19/19；不能把 raw 100/100 直接描述成 100 个独立语义样本。答案与计划的 6 条差异（94/100 计划口径）保留在逐用例报告中，不能用单一口径覆盖。历史报告不删除、不覆盖。

2026-10-27 使用 `deepseek/deepseek-v4.1-flash` 对同一 `strict-model-v3-100` 套件完成首轮和复跑：

| 阶段 | 通过 | SQL 执行率 | 模型完成率 | 平均耗时 | 运行时 SQL 自愈 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 旧版首轮 | 79/100 | 100% | 88% | 32,545.6 ms | 1/1 |
| 2026-10-27 最终轮 | 100/100 | 100% | 100% | 31,846.3 ms | 2/2 |
| 旧快照 · 2026-11-10 | 100/100 | 100% | 100% | 17,958.0 ms（3 worker） | 2/2 |

首轮 21 条失败中，12 条为模型解读问题，9 条为结果口径问题。修正 SQL 指令、业务口径、空 SQL/全空聚合/解读重试和验收逻辑后，同套件复跑达到 100/100：修复 21 条、回归 0 条。**21 条不能全部归因于运行时自愈**；完整闭环是评测发现问题 → 修正约束和重试逻辑 → 独立验收再评测。最终轮 2 条运行时 SQL 自愈均成功。

最终轮由 3 个隔离进程运行，报告保存 `runtime`、`source_sha256`、`case_manifest_sha256` 和 `evaluation_contract`。完整结果见 首轮历史报告（已从精简归档移出；可用 `python -m app.evaluation.run --suite regression` 重跑） 与 [最终轮 JSON](evaluations/archive/evaluation-v3-100-2026-10-27.json)。该成绩是带日期的在线能力快照，不是 CI 固定分数。

归档的 100/100 只代表 2026-10-27 的模型、网络和数据条件下的一次快照，不应被表述为稳定承诺；用当前配置重新运行时，应以新生成的带日期报告为准，不要把未归档的临时抽查写成正式成绩。

2026-10-27 的旧版 18 条快照为 **5/18 通过、命中率 27.8%、SQL 执行率 55.6%、模型完成率 44.4%、平均每条 15.4 秒**。该结果用于定位 Qwen thinking、空 SQL、SQL 修复、语义口径和解读回退问题，不代表当前 100 条套件成绩；完整报告见 `python -m app.evaluation.run`（原报告未保留）。

页面不会自动运行评测，需点击提交评测任务。任务进入 SQLite 队列后由单执行槽领取，页面轮询进度；任务支持取消、重试和两次运行对比。提交任务通过 FastAPI `BackgroundTasks` 执行，其他排队任务需要显式 claim worker 继续消费；当前没有常驻分布式 worker。

指标定义：

- **答案正确率（answer-correct）**：严格模型链路、独立参考 SQL 结果验收和 grounded 模型解读全部通过的用例数 / 总数。这是主指标。
- **计划正确率（plan-correct）**：意图、指标和必需表路由符合预期的用例数 / 总数，独立于答案是否正确。
- **SQL 执行率**：完整用例的所有轮次均成功执行的用例数 / 总数。
- **模型完成率**：完整用例的所有轮次均由模型生成或修复 SQL、并由模型解读的用例数 / 100。
- **平均响应时间**：每条完整用例耗时均值；追问包含前置轮次。

API 返回 `suite_version`、模型名、评测时间、`answer_correct[_rate]`、`plan_correct[_rate]`、执行状态和逐用例 `id`、`setup_question`、模型来源、尝试次数与失败原因；评测任务表和对比接口也持久化这两个口径。数据集接口为 `GET/POST /api/evaluation/datasets`，实验接口为 `GET/POST /api/evaluation/experiments`，反馈接口为 `GET/POST /api/evaluation/feedback`；任务接口为 `POST /api/evaluation/tasks`、`GET /api/evaluation/tasks`、`GET /api/evaluation/tasks/{id}`、`POST /api/evaluation/tasks/{id}/cancel`、`POST /api/evaluation/tasks/{id}/retry`；`GET /api/evaluation/compare?baseline=...&candidate=...` 返回答案/计划正确数、正确率、执行率、平均耗时，以及新增修复和新增回归的用例。报告保存在被 Git 忽略的 `data/evaluation_tasks.db`；归档报告会作为只读历史任务导入。

## 历史快照

2026-10-26 的旧版 6 条截图记录为 **4/6 通过、命中率 66.7%、SQL 执行率 83.3%**。旧版部分断言只校验行数或榜首，不能与当前 100 条严格套件横向比较。历史图片保留于 [旧版结果截图](images/atlas-evaluation-latest.png)。

## 评测中台

评测中台把一次运行视为一条可追踪、可复用的质量记录，而不是一个阻塞式 HTTP 请求：

- 创建任务时校验数据集、实验、模型和密钥；任务以优先级进入 SQLite 队列。
- 数据库原子领取保证只有一个执行槽；FastAPI BackgroundTasks 执行提交的任务并把进度写入 SQLite，页面每 3 秒轮询。
- 显式执行只处理提交的指定任务；其他排队任务由显式 claim worker 继续消费，避免误执行其他任务。
- 支持取消排队任务、对运行中任务发出取消信号，以及基于原任务重试。
- 完成后保存脱敏汇总、逐用例结果和运行元数据，不保存模型密钥。
- 任务历史包含运行时任务与 `docs/evaluations/` 归档任务。
- 数据集版本记录用例子集、数量、题目/意图/基准 SQL 快照和校验和；任务运行前会校验快照，发现基准被静默修改时拒绝执行。失败回流候选审核后会生成新的可执行数据集。
- 实验把同一假设下的多次模型运行组织在一起。
- 失败用例可从已完成任务自动生成回归候选，保留原问题、预期指标和失败原因；必须人工审核后才会生成数据集版本并进入后续评测，避免把模型错误答案固化成金标准。
- 对比接口按用例 ID 计算 `新增修复`、`新增回归` 与指标差值，并返回 `comparable`、`comparability` 和说明；数据集、用例清单、来源哈希或模型不一致时，差值只能用于定位，不能作为单一变量的因果结论。来源哈希覆盖 `app/` 下的 Python 与 YAML 文件，并与 `git_head`、`app_dirty` 和数据库指纹一起归档；尚未覆盖完整仓库、模型配置和全部 Prompt 模板。

这套能力是可运行的项目级评测中台，但仍不是跨组织评测平台：当前使用 SQLite 任务队列和单执行槽，没有分布式任务集群、跨租户权限、自动人工标注或线上抽样回流。

## 复现与离线回归

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m app.evaluation.run
python -m app.evaluation.run --suite scope --min-hit-rate 100
python -m app.evaluation.run --suite rules --min-hit-rate 100
python -m app.evaluation.run --suite retrieval --min-hit-rate 100
python -m app.evaluation.run --suite natural --min-hit-rate 100
python -m app.evaluation.run --suite large-schema --min-hit-rate 90
# 需要已启用模型；以下会消耗在线配额，不是 CI 固定门禁
python -m app.evaluation.run --suite colloquial-frozen --min-hit-rate 0
node --check app/static/app.js
node --check app/static/shell.js
node --check app/static/sessions.js
node --check app/static/data-platform-page.js
node --check app/static/evaluation-page.js
```

真实模型评测需先在 `/models` 保存并启用模型，会调用在线 API 并消耗模型配额。标准测试固定关闭在线模型和 BGE 下载，用真实本地数据和受控模型响应验证验收器、自愈边界和失败分类。CI 在 `LLM_ENABLED=false`、`USE_BGE=false` 下运行模型评测冒烟检查，验证入口与未配置状态，不产生在线模型成绩；真实模型评测需手动执行并记录日期。当前全量测试为 **341 passed**（`test` 任务：336 非浏览器 + 5 Playwright E2E，含 DSN 加密落盘、第二业务域 SaaS 泛化与 AST 租户行级权限验证），另有独立 `postgres-integration`（非超管 PostgreSQL 16）与 `mysql-integration`（非 root MySQL 8.0）CI 任务验证只读与真实超时。来源哈希只覆盖 Git 跟踪的 Python/YAML 源文件，字段细节见 [PROVENANCE.md](PROVENANCE.md)。
