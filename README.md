# Atlas BI｜电商 NL2SQL 智能分析平台

**用中文问经营数据，生成只读 SQL，并解释可核对的查询结果。**

Atlas BI 是一个面向固定电商业务域的自托管 NL2SQL 分析应用。它将自然语言问题转换为受约束的只读 SQL，并保留规划、检索、执行、验收和解读证据，便于本地演示、评测和二次开发。

[![CI](https://github.com/sun-sh/atlas-bi-nl2sql/actions/workflows/ci.yml/badge.svg)](https://github.com/sun-sh/atlas-bi-nl2sql/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-1f6feb)
![License](https://img.shields.io/badge/License-MIT-yellow)

![Atlas BI 查询结果](docs/images/readme/atlas-query-result.png)

一张真实回答应同时保留结论、结果表、SQL 和执行证据；上图是离线规则模式下的 ROI 查询示例。

[快速开始](#快速开始) · [架构](#架构) · [评测](#评测) · [API](docs/API.md) · [边界](#设计边界) · [文档](#文档)

> 适合想研究“自然语言分析如何做到可执行、可验收、可审计”的开发者。默认使用固定电商数据和规则 SQL，无需模型即可运行；配置 OpenAI 兼容接口后可启用模型生成、修复和解释。

## 核心能力与工程亮点

- **LangGraph 有界自修复工作流**：串联意图守卫 → Schema 证据检索 → 结构化规划 → SQL 生成与有限次自修复 → AST 门禁 → 只读执行 → 结果验收与解读，控制执行预算并记录每次修复的原始 SQL 与错误。
- **`semantic.yaml` 单一事实源**：统一维护表、列、枚举、别名、时间词与指标 `expr + filters`，驱动 SQLite DDL、Prompt、规则 SQL、过滤条件映射、概览指标与评测常量。
- **`sqlglot` AST 只读安全门禁**：单条 `SELECT`、表/函数白名单、跨 Schema 与敏感字段拦截（允许用作 JOIN 键）、禁止 `SELECT *`、JOIN 与子查询深度限制，配合只读连接、超时、取消与行数上限。
- **基于 `result_digest` 的事实校验与严格评测**：模型解读须通过数字、排名和趋势核对，否则自动降级为确定性摘要；严格评测分离报告 `answer_correct` 与 `plan_correct`。
- **SSE 流式输出**：先返回可信结果、SQL 和执行证据，再流式输出受摘要约束的模型解读。
- **数据与评测中台**：数据源快照、质量规则、指标与血缘；版本化数据集、实验、任务队列、取消/重试、运行对比和失败用例回流。
- **可选检索后端**：核心安装使用本地 IDF；BGE、Qdrant 与 Elasticsearch 通过 `requirements-retrieval.txt` 按需启用（当前 5 表演示域默认只把检索作为证据）。

## 快速开始

需要 Python 3.10+，CI 使用 Python 3.12。

```bash
git clone https://github.com/sun-sh/atlas-bi-nl2sql.git
cd atlas-bi-nl2sql
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS / Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python -m app.nl2sql.seed
python -m uvicorn app.api.main:app --reload --port 8000
```

也可以运行 `run.ps1`（Windows）、`./run.sh`（macOS / Linux），或使用 Docker 一键启动：

```bash
docker compose up --build
```

打开 <http://127.0.0.1:8000/workspace> 开始提问。

默认安装不包含 BGE、Qdrant 或 Elasticsearch，`USE_BGE=false`，检索走本地 IDF。需要使用完整检索后端时：

```bash
python -m pip install -r requirements-retrieval.txt
```

### 页面

| 页面 | 地址 |
| --- | --- |
| 分析会话 | <http://127.0.0.1:8000/workspace> |
| 经营总览 | <http://127.0.0.1:8000/overview> |
| 检索与证据 | <http://127.0.0.1:8000/evidence> |
| 数据中台 | <http://127.0.0.1:8000/data-assets> |
| 评测中台 | <http://127.0.0.1:8000/evaluation> |
| 模型配置 | <http://127.0.0.1:8000/models> |
| OpenAPI | <http://127.0.0.1:8000/docs> |

## 产品界面

| 数据中台 | 评测中台 |
| --- | --- |
| ![数据中台](docs/images/readme/atlas-data-platform.png) | ![评测中台](docs/images/readme/atlas-evaluation.png) |

更多界面可通过本地运行后的页面入口查看。模型配置截图不放入公开首页，避免展示个人或内部服务地址。

## 接入模型

未配置模型时，系统使用确定性规则生成器，可离线运行和验证。配置 OpenAI 兼容接口后，SQL 生成、修复和结果解读走模型；严格模型评测始终关闭规则补全。

可在 `/models` 页面配置，也可使用环境变量：

```bash
export LLM_ENABLED=true
export LLM_PROVIDER=openai
export LLM_BASE_URL=https://api.openai.com/v1
export OPENAI_API_KEY=...
export LLM_MODEL=gpt-4.1-mini
```

模型配置默认保存在 `data/model_config.json`，已排除在 Git 之外。公共接口不会返回 API Key，部署时仍应配合文件权限或密钥管理服务。

## 架构

系统由查询控制面、数据中台和评测中台组成，共用一个 FastAPI 进程和本地 SQLite。模型只负责理解、生成、修复和表达；工具选择、权限边界、执行预算与验收规则由系统控制。

```mermaid
flowchart LR
    U[用户] --> W[Web 工作台]
    W --> A[FastAPI]

    subgraph Query[查询控制面]
        G[LangGraph]
        R[Schema 证据]
        P[规划]
        S[SQL 生成 / 修复]
        V[AST 门禁]
        D[(只读业务库)]
    end

    subgraph Data[数据中台]
        DS[数据源与快照]
        QR[质量 / 指标 / 血缘]
    end

    subgraph Eval[评测中台]
        EDT[版本化数据集]
        EQ[任务队列]
        ER[报告与对比]
    end

    A --> G
    G --> R --> P --> S --> V --> D
    S -.可选.-> M[OpenAI 兼容模型]
    A --> Data
    A --> Eval
    D --> G
    G --> W
```

更完整的组件边界、状态机、存储模型与失败处理见 [ARCHITECTURE.md](docs/ARCHITECTURE.md)；评测来源签名的字段和门禁见 [PROVENANCE.md](docs/PROVENANCE.md)。

## 评测

固定数据集上的通过率不等于开放域生产准确率。当前 v3-103 规则集覆盖 19 个题型族，严格模型评测同时独立报告 **answer-correct** 和 **plan-correct**；报告来源与快照校验规则见 [PROVENANCE.md](docs/PROVENANCE.md)。

| 套件 | 当前结果 | 说明 |
| --- | ---: | --- |
| pytest | **341 passed** (+PG16 & MySQL8) | `test` 任务 341 passed（336 非浏览器 + 5 Playwright E2E，含 SSE 粘帧、独立 `DBAPIAdapter` 边界、DSN 加密落盘、第二业务域 SaaS 泛化、AST 租户 RLS 与故障注入）；非超管 PostgreSQL 16 与非 root MySQL 8.0 在独立 CI 任务验证只读与真实超时 |
| 严格模型回归（历史 v3-100） | 答案 **100/100**；计划 **94/100** | 19 个题型族；自愈 2/2；v3-103 当前仅重跑规则链路 |
| 独立 holdout | 答案 **30/30**；计划 **28/30** | 不参与调参的 30 条固定用例；自愈 3/3 |
| 冻结口语 | 答案 **11/13**；计划 **9/13** | 10 条可回答、3 条应澄清；小样本快照 |
| 规则等价（当前 v3-103） | **103/103** | 新增 3 条裸标量销售；确定性规则链路，不代表模型能力 |
| 自然语言确定性端到端 | **15/15** | 8 个题型族 |
| 范围守卫 | **7/7** | 澄清/拒答不产生 SQL 或结果行 |
| 检索搜索消融 | Top-1 **91.7%**；MRR **0.9444**；recall@3/@4 **100%** | 5 表小样本；Top-3 已饱和，仅作回归检查 |
| 40 表检索消融 | Top-4 **66.7%**；闭包 **91.7%**；接近相同 token 上限 Top-K **91.7%** | synthetic；闭包无召回增益，只保留为可复现实验 |

在线模型分数是带日期、模型和 source hash 的能力快照，不是固定 CI 承诺。评测口径、报告路径和复现方式见 [EVALUATION.md](docs/EVALUATION.md)。

## 验证

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m app.evaluation.run --suite scope --min-hit-rate 100
python -m app.evaluation.run --suite rules --min-hit-rate 100
python -m app.evaluation.run --suite retrieval --min-hit-rate 100
python -m app.evaluation.run --suite natural --min-hit-rate 100
python -m app.evaluation.run --suite large-schema --min-hit-rate 90
# 需要已启用模型并消耗在线配额
python -m app.evaluation.run --suite colloquial-frozen --min-hit-rate 0
node --check app/static/app.js
node --check app/static/shell.js
node --check app/static/sessions.js
node --check app/static/data-platform-page.js
node --check app/static/evaluation-page.js
```

标准测试默认关闭在线模型和 BGE 下载。CI 在 Python 3.12、`LLM_ENABLED=false`、`USE_BGE=false` 下运行确定性门禁，不生成在线模型成绩。

## 目录结构

```text
app/
  api/
    main.py              FastAPI 应用装配、安全头、限流、会话与查询/SSE 入口
    schemas.py           请求/响应 Pydantic 模型
    routers/             按域拆分的 APIRouter（data_platform / evaluation / models）
  evaluation/           评测 CLI 与压测
  domains/               多业务域语义定义（含第二业务域 saas_semantic.yaml）
  nl2sql/
    semantic.py          读取 semantic.yaml，渲染 Schema、SQL 与指标
    domains.py           多业务域语义注册、跨 Schema 校验与 SaaS 种子数据
    rls.py               租户身份传播（X-Tenant-Id）与 sqlglot AST 级行级权限（RLS）
    secrets.py           外部 DSN Fernet（AES+HMAC）加密落盘与旧明文自动迁移
    workflow.py          LangGraph 查询状态机
    retrieval.py         本地 IDF；可选 BGE/Qdrant/Elasticsearch
    retrieval_benchmark.py 40 表 synthetic Schema 与关系闭包消融
    structured_planner.py semantic.yaml 强约束的 LLM 结构化规划
    planner.py           意图、时间、指标、筛选与上下文继承
    generator.py         模型 SQL、规则 SQL、有限修复
    sql_engine.py        方言校验、只读适配器与结果限制
    harness.py           运行预算、取消与 SQL 策略
    result_insight.py    结果摘要、模型解读与事实校验
    data_platform.py     数据源、快照、质量、指标、血缘与审计
    evaluation.py        严格模型评测与离线套件
    evaluation_tasks.py  数据集、实验、队列、重试与失败回流
  semantic.yaml          业务语义单一事实源
  static/                前端资源
data/                    本地数据库、会话与模型配置（不入库）
docs/                    架构、API、运行、评测与审计
tests/                   自动化测试与浏览器端到端测试
```

## 设计边界

- 默认演示域使用固定种子的电商五表数据，同时通过 `app/domains/saas_semantic.yaml` 与 `app/nl2sql/domains.py`（`GET /api/domains`）提供第二套 **B2B SaaS 订阅与用量分析**业务域验证跨 Schema 泛化；离线规则/自然语言生成套件仍以电商域为默认评测基线。
- 可答性判定先用规则快筛；模型启用时由受 `semantic.yaml` 枚举约束的结构化 Planner 做语义规划，非法输出才回退规则。它仍不能替代完整权限系统、审计策略和人工复核。
- 查询执行层已支持基于 `X-Tenant-Id` 请求头与 `sqlglot` AST 重写的**租户行级权限（RLS）隔离**（覆盖顶层 `SELECT`、CTE、子查询与 `LEFT JOIN`，防止 `OR 1=1` 绕过）；数据中台控制面本身仍为单工作区本地管理员模型，不含 SSO 或外部 RBAC。
- 数据中台的指标目录当前用于治理、负责人和版本元数据展示；新增目录指标不会自动进入 `semantic.yaml`、Planner 或 SQL 生成器。运行时可执行指标仍需在语义层和对应评测契约中显式发布。
- PostgreSQL/MySQL 是可选 DB-API 查询适配器，适配器自身独立校验单条只读 `SELECT` 并强制会话级 `READ ONLY` 与语句超时；CI 已使用真实 **PostgreSQL 16（`NOSUPERUSER` 读写角色 + `pg_sleep` 超时）** 和 **MySQL 8.0（非 root 读写账号 + `SLEEP` 超时）** 验证。目前仍缺少连接池与跨线程主动取消。
- 外部数据源 DSN 通过 `app/nl2sql/secrets.py` 使用 **Fernet（AES + HMAC）认证加密**保存为 `enc:v1:...` 密文（主密钥来自 `ATLAS_DSN_MASTER_KEY` 或 `0o600` 本地密钥文件，启动时自动迁移旧明文），公开接口与错误日志均脱敏；外部数据服务当前仍仅支持 SQLite 快照。
- `/api/metrics` 是进程内指标，不含网关、连接池或模型供应商侧的全局观测。
- 评测中台使用 SQLite 任务队列和单执行槽，不是分布式评测平台。
- 默认 SQL 生成只使用确定性必需表；检索是证据和可选补充。5 表演示域 Top-3 即完全召回，未测得稳定生成增益；40 表 synthetic benchmark 显示外键闭包与接近相同 token 上限的纯 Top-K 召回相同，因此仅作为可复现实验保留。
- 严格回归、holdout 和冻结口语都是项目定义的小样本快照，不是开放域准确率或生产 SLA。

## 文档

- [API](docs/API.md)：HTTP 接口、SSE 事件与调用示例。
- [架构](docs/ARCHITECTURE.md)：组件边界、Agent 状态机、数据库切换与失败模型。
- [运行手册](docs/OPERATIONS.md)：启动、健康检查、管理令牌、部署与故障定位。
- [评测说明](docs/EVALUATION.md)：数据集、判分契约、报告、任务队列与历史快照。
- [项目审计](docs/AUDIT.md)：已修复风险、生产化缺口与项目边界。
- [安全策略](SECURITY.md)：SQL 门禁、密钥管理与漏洞报告流程。
- [贡献指南](CONTRIBUTING.md)：开发流程、测试要求与提交检查。

## License

MIT，见 [LICENSE](LICENSE)。
