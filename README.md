# Dual-Physicist

Dual-Physicist 面向理论物理研究，把猜想、推导、数值检验和文献证据串成可复查的工作过程。一次计算可以排除某个解释，也可能暴露原先忽略的假设。Codex 可以把这些发现带回与 Gemini 的讨论，帮助研究者修订模型、理解物理机制并决定下一项检验。

## Quick Start

把仓库链接或本地路径交给能访问本地文件并运行终端命令的 AI，例如 VS Code 中的 Codex。将下方的科研项目路径替换为你自己的绝对路径，再把整段提示发给 AI。

```text
请根据这个仓库的 README.md，在我的电脑上部署 Dual-Physicist。

1. 在工具目录创建虚拟环境并安装依赖，注册 gemini_collaboration MCP，保留已有 Codex 设置。通过环境变量 GEMINI_API_KEY 传递密钥，只检查该变量是否已设置。运行仓库的离线测试，确认 MCP 工具可发现。
2. 在 <科研项目绝对路径> 初始化独立的科研项目。按 templates/research_project/ 复制目录和文件，包括 AGENTS.md 和 .gitignore。若目标目录已有内容，按需合并协作规则和模板，保留已有研究记录。
3. 完成后告诉我安装目录、科研项目目录、离线检查结果，以及如何开启第一个科研会话。
```

配置完成后，用 VS Code 打开科研项目目录并新建 Codex 会话。 [手动安装与配置](#安装与使用) · [科研项目模板说明](templates/research_project/README.md)

## 科研协作

**Codex** 倾向于组织问题、独立推导、实施计算和整理证据。**Gemini** 倾向于提出候选机制、连接相关理论、审查论证及协助写作。双方都可以推导、质疑和提出新假设。研究者决定方向、授权范围、预算与对外使用的结论。

1. 从一个明确问题和必要背景出发。条件允许时，让两个 Agent 先独立提出解释或判断，再比较各自依赖的假设。
2. 找出能区分解释的证据，例如极限情形、反例、最小可复现算例或一手文献。由 Codex 实施或核验，再把结果和适用条件带回讨论。
3. 根据证据收窄、修正或放弃主张。把可以复查的结论及未决分歧写入项目记录，再决定下一步。

这是建议的反馈过程。每项任务的协作方式和投入由问题本身决定。有关独立判断、证据与研究者责任的考虑，见 [设计理念](DESIGN_PHILOSOPHY.md)。 [科研反馈闭环图](assets/scientific-feedback-loop.svg)

## 系统架构

![系统总体架构。Codex 访问本地科研文件并经 stdio 调用 MCP，MCP 读取授权附件、写入会话记录并经 SDK 访问云端 Gemini。](assets/system-architecture.svg)

Codex 从项目中选择本轮必要材料，并通过 `gemini_collaborate` 传入消息和经授权的附件。服务读取 [Gemini 角色提示](gemini_physicist.md)，调用 Interactions API，再将回答、可用来源和调用信息交还给 Codex。服务根据项目根目录写入会话记录，研究资料的筛选和结论的归档由研究者与 Codex 完成。

## Context、Memory 与 Session

![Context 与 Memory。Codex 筛选本地研究材料，经 MCP 与 Gemini 的会话交换，并把经核验的结果整理回项目。](assets/context-memory.svg)

| 概念               | 项目中的用途                                                                                                                                    |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| **Context**  | `research/context.md` 保存研究目标、模型、定义与约束。Codex 选择与本轮有关的部分。                                                            |
| **Memory**   | `research/memory.md` 保留可追溯的结论、证据、猜想和失败经验，供后续课题与会话查询。                                                           |
| **Progress** | `research/progress.md` 记录当前路线、困难和下一项验证。                                                                                       |
| **Session**  | `session_id` 标识一个项目中的 Gemini 讨论。`session.json` 保存最近成功的 Interaction ID、调用参数和使用量，`discussion.md` 保存可读对话。 |

研究项目各有独立的记录。本地 Memory 可由同一项目的多次讨论共享，Codex 会话与 Gemini 的云端讨论各自保有上下文。`new` 开启讨论，`continue` 接续已有的成功讨论，`fresh` 分配新标识，供独立审查使用。省略策略时，`auto` 按所给标识复用或创建讨论。遇到 `context_unavailable` 时，可依据本地记录和核验过的证据，整理简要背景后开启新讨论。

收到完整文本回答后，MCP 才会写入 `research/discussions/<session_id>/`。此前保存的档案仍可查阅。最新调用状态和会话锁保存在 `research/.dual-physicist/`，其中只保存运行元数据。

### 动态模型选择

Codex 按研究价值、任务难度与出错成本选择模型和 Thinking Level。MCP 根据 [model_routes.toml](model_routes.toml) 解析模型别名并校验显式思考等级。

| 档位         | Gemini API 模型 ID        | 默认 Thinking Level | 典型用途与 `mode`                                                                                |
| ------------ | ------------------------- | ------------------- | -------------------------------------------------------------------------------------------------- |
| `economy`  | `gemini-3.1-flash-lite` | `low`             | `write` 做翻译或格式整理，`knowledge` 提取文献信息                                             |
| `fast`     | `gemini-3.8-flash`      | `medium`          | `knowledge` 做常规咨询、文献初筛或论文初读                                                       |
| `research` | `gemini-4-hydrogen`     | `high`            | `discussion` 做多轮理论讨论，`explore` 探索机制，`critique` 审查推导，`write` 辅助学术写作 |
| `deep`     | `gemini-4-carbon`       | `high`            | 获准后用 `explore` 探索关键理论，或用 `critique` 审查关键推导                                  |

`mode` 描述本轮要做的工作。表中搭配供参考，同一种 `mode` 可以按任务难度和预算选择不同模型。

新讨论可以指定 `model`（别名或准确的 Gemini API 模型 ID），也可用 `GEMINI_MODEL` 设默认值。两者均省略时采用 `research`。已接续的讨论保持原模型，可逐轮调整受支持的 `thinking`。需要换模型时用 `new` 或 `fresh`。`thinking` 参数优先于 `GEMINI_THINKING` 和映射中的默认等级。直接使用映射表外的 ID 时，可省略思考等级及其环境变量，采用服务商默认值。

## 项目文件与科研模板

```text
Dual-Physicist/
├── README.md
├── DESIGN_PHILOSOPHY.md
├── gemini_mcp.py
├── gemini_physicist.md
├── model_routes.toml
├── requirements.txt
├── assets/
├── templates/
│   └── research_project/
└── tests/
```

科研项目与工具目录分开放置。[科研工作区模板](templates/research_project/README.md)提供可复制的 `AGENTS.md`、研究状态文件和用于推导、模拟、文献及论文的参考目录。可复制整套模板，也可选用其中的文件并入现有项目。

## 安装与使用

以下步骤以 Windows 上的 VS Code Codex 为例。使用 Python 3.11 或以上，在工具目录安装 [固定版本依赖](requirements.txt)。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

在 `~/.codex/config.toml` 加入以下注册。也可在可信项目的 `.codex/config.toml` 注册。将示例路径改为本机的工具安装路径。让启动 VS Code 的进程继承 `GEMINI_API_KEY`。

```toml
[mcp_servers.gemini_collaboration]
command = 'C:\path\to\dual-physicist\.venv\Scripts\python.exe'
args = ['C:\path\to\dual-physicist\gemini_mcp.py']
env_vars = ["GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_THINKING"]
startup_timeout_sec = 20
tool_timeout_sec = 1800
```

配置后重载 Codex 并开启新会话。若调整了环境变量，退出并重启 VS Code 以继承新值。可在 MCP Servers 或通过 `codex.cmd mcp list` 检查注册情况。 [Codex MCP 配置](https://learn.chatgpt.com/docs/extend/mcp?surface=ide)

在 VS Code 中打开科研项目，采用模板或将 [协作规则](templates/research_project/AGENTS.md) 合并到现有的 `AGENTS.md`。使用该项目的绝对路径作为 `project_dir`。可在 Codex 中提出如下请求。

> 请用 Dual-Physicist 独立审查这段推导。用 fresh 开启讨论，只分享我允许发送的模型、假设和证明。优先检验能区分两种解释的极限情形，再汇报证据与未决问题。

工具通过 `message` 接收问题，`file_paths` 接收项目内获准传输的文件，`session_id` 和 `context_policy` 指定会话。`mode` 可用 `discussion`、`explore`、`critique`、`knowledge` 或 `write` 描述本轮任务。

工具默认提供 Google Search Grounding，`search="auto"` 也会提供该工具。调用前确认本轮消息、附件和继承的会话上下文均获准用于搜索。任何一项未经授权或授权不明确时，显式传入 `search="off"`。Gemini 按任务决定是否实际检索。[Google Search 说明](https://aistudio.google.com/docs/google-search)

`max_output_tokens` 默认 **32,768**，思考和回答共用此额度。可从 32 起逐轮调整。在当前同步非流式调用中，`deep`（Carbon）的单次生成上限为 32,768，Hydrogen、3.8 Flash 和 3.1 Flash-Lite 均为 65,536。[Gemini 4 限制](https://aistudio.google.com/docs/thinking#token-limits) · [3.8 Flash](https://aistudio.google.com/docs/models/gemini-3.8-flash) · [3.1 Flash-Lite](https://aistudio.google.com/docs/models/gemini-3.1-flash-lite)

Google 按实际输入、缓存、思考和正文用量计费。增加 Token 上限允许模型生成更多内容，未用额度无费用。Gemini 3 及以上模型的搜索费按实际查询次数计算。一次调用可以触发多次查询，计费数可能高于响应展示的查询数。[Gemini API 价格](https://aistudio.google.com/docs/pricing) · [搜索计费](https://aistudio.google.com/docs/google-search#pricing)

Gemini 请求使用 Google 服务端默认截止时间。Codex 对整轮 MCP 前台调用最多等待 1,800 秒，重试也计入这个时间。[Google API 错误说明](https://aistudio.google.com/docs/api-errors#api-error-codes) · [Codex MCP 超时配置](https://learn.chatgpt.com/docs/extend/mcp?surface=ide)

## 当前功能与局限

- **已实现。** 项目内讨论的新建、续接与隔离，按别名选择模型和校验 Thinking Level，UTF-8 研究文件及 PDF 附件，Google Search 与本地会话记录。工具校验附件路径与常见凭据格式。每次可传最多 8 个附件，文本合计最多 512 KiB，PDF 合计最多 4 MiB。调用前由研究者和 Codex 确认可外发内容。
- **运行边界。** Gemini 端的 Interactions 在云端保存，续接依赖其有效性。每个会话最多 8 次 API 尝试。可重试的 HTTP 429 或连接失败最多重试一次。调用失败会返回状态，模型选择仍由 Codex 和研究者决定。 [Google Interactions API](https://aistudio.google.com/docs/interactions-overview)
- **验证范围。** 离线测试覆盖工具发现、会话隔离、校验、错误处理和记录。此前的通信测试实测了四个配置模型的生成与搜索，以及 Hydrogen 和 Carbon 的续接与 `fresh`。证据反馈与独立审查属于协作规则，其科研效率、结论质量和模型互补性仍需通过具体任务评估。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -X utf8 tests/smoke_test_models.py
```

第二条命令默认离线检查当前部署。显式传入 `--live` 才会调用 Gemini，可能计费。可用 `--model research --no-search` 限定模型并关闭搜索，用 `--output .venv/model-test-results.json` 保存本地明细。
