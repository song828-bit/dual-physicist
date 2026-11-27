# Dual-Physicist

Dual-Physicist 面向理论物理研究，把猜想、推导、数值检验和文献证据串成可复查的工作过程。一次计算可以排除某个解释，也可能暴露原先忽略的假设。Codex 可以把这些发现带回与 Gemini 的讨论，帮助研究者修订模型、理解物理机制并决定下一项检验。

## 科研协作

**Codex** 倾向于组织问题、独立推导、实施计算和整理证据。**Gemini** 倾向于提出候选机制、连接相关理论、审查论证及协助写作。双方都可以推导、质疑和提出新假设。研究者决定方向、授权范围、预算与对外使用的结论。

1. 从一个明确问题和必要背景出发。条件允许时，让两个 Agent 先独立提出解释或判断，再比较各自依赖的假设。
2. 找出能区分解释的证据，例如极限情形、反例、最小可复现算例或一手文献。由 Codex 实施或核验，再把结果和适用条件带回讨论。
3. 根据证据收窄、修正或放弃主张。把可以复查的结论及未决分歧写入项目记录，再决定下一步。

这是建议的反馈过程。每项任务的协作方式和投入由问题本身决定。有关独立判断、证据与研究者责任的考虑，见 [设计理念](DESIGN_PHILOSOPHY.md)。

## 系统架构

```mermaid
flowchart LR
    subgraph local["本机"]
        human["研究者"]
        codex["VS Code Codex"]
        subgraph project["当前科研项目"]
            state["Context · Memory · Progress<br/>推导、代码与证据"]
            logs["会话记录<br/>discussion.md · session.json"]
        end
        mcp["本地 stdio MCP<br/>gemini_collaborate"]
        sdk["Google Gen AI Python SDK"]
    end
    api["Gemini Developer API<br/>Interactions v1"]

    human -->|"设定目标、授权与预算"| codex
    codex -->|"交付核验结果与未决问题"| human
    codex <-->|"读取材料、整理证据"| state
    logs -->|"读取历史与调用状态"| codex
    codex <-->|"本轮问题、获准材料与回复"| mcp
    mcp <-->|"调用与返回"| sdk
    sdk <-->|"HTTPS"| api
    mcp -->|"保存讨论与调用状态"| logs
```

Codex 从项目中选择本轮必要材料，并通过 `gemini_collaborate` 传入消息和经授权的附件。服务读取 [Gemini 角色提示](gemini_physicist.md)，调用 Interactions API，再将回答、可用来源和调用信息交还给 Codex。服务根据项目根目录写入会话记录，研究资料的筛选和结论的归档由研究者与 Codex 完成。

## Context、Memory 与 Session

| 概念               | 项目中的用途                                                                                                                                    |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| **Context**  | `research/context.md` 保存研究目标、模型、定义与约束。Codex 选择与本轮有关的部分。                                                            |
| **Memory**   | `research/memory.md` 保留可追溯的结论、证据、猜想和失败经验，供后续课题与会话查询。                                                           |
| **Progress** | `research/progress.md` 记录当前路线、困难和下一项验证。                                                                                       |
| **Session**  | `session_id` 标识一个项目中的 Gemini 讨论。`session.json` 保存最近成功的 Interaction ID、调用参数和使用量，`discussion.md` 保存可读对话。 |

研究项目各有独立的记录。本地 Memory 可由同一项目的多次讨论共享，Codex 会话与 Gemini 的云端讨论各自保有上下文。`new` 开启讨论，`continue` 接续已有的成功讨论，`fresh` 分配新标识，供独立审查使用。省略策略时，`auto` 按所给标识复用或创建讨论。遇到 `context_unavailable` 时，可依据本地记录和核验过的证据，整理简要背景后开启新讨论。

### 动态模型选择

Codex 按研究价值、任务难度与出错成本选择模型和 Thinking Level。MCP 根据 [model_routes.toml](model_routes.toml) 解析模型别名并校验显式思考等级。

| 别名         | 默认 Thinking Level | 适合的工作                   |
| ------------ | ------------------- | ---------------------------- |
| `economy`  | `low`             | 翻译、格式转换、信息抽取     |
| `fast`     | `medium`          | 常规咨询、文献初筛           |
| `research` | `high`            | 理论分析、推导审查和多轮讨论 |
| `deep`     | `high`            | 获准后用于关键推导或理论审查 |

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
tool_timeout_sec = 240
```

配置后重载 Codex 并开启新会话。若调整了环境变量，退出并重启 VS Code 以继承新值。可在 MCP Servers 或通过 `codex.cmd mcp list` 检查注册情况。 [Codex MCP 配置](https://learn.chatgpt.com/docs/extend/mcp?surface=ide)

在 VS Code 中打开科研项目，采用模板或将 [协作规则](templates/research_project/AGENTS.md) 合并到现有的 `AGENTS.md`。使用该项目的绝对路径作为 `project_dir`。可在 Codex 中提出如下请求。

> 请用 Dual-Physicist 独立审查这段推导。用 fresh 开启讨论，只分享我允许发送的模型、假设和证明。优先检验能区分两种解释的极限情形，再汇报证据与未决问题。

工具通过 `message` 接收问题，`file_paths` 接收项目内获准传输的文件，`session_id` 和 `context_policy` 指定会话。`mode` 可用 `discussion`、`explore`、`critique`、`knowledge` 或 `write` 描述本轮任务。可用 `max_output_tokens` 调整生成上限，工具默认 8192，允许 32–65536，思考 token 也计入上限。需要使用 Google Search Grounding 时，确认本轮材料和接续上下文都获准用于搜索，再显式设 `search="on"`。默认关闭搜索。

## 当前功能与局限

- **已实现。** 项目内讨论的新建、续接与隔离，按别名选择模型和校验 Thinking Level，UTF-8 研究文件及 PDF 附件，显式搜索和本地会话记录。工具校验附件路径与常见凭据格式。每次可传最多 8 个附件，文本合计最多 512 KiB，PDF 合计最多 4 MiB。调用前由研究者和 Codex 确认可外发内容。
- **运行边界。** Gemini 端的 Interactions 在云端保存，续接依赖其有效性。每个会话最多 8 次 API 尝试。可重试的 HTTP 429 或连接失败最多重试一次。调用失败会返回状态，模型选择仍由 Codex 和研究者决定。 [Google Interactions API](https://aistudio.google.com/docs/interactions-overview)
- **验证范围。** 离线测试覆盖工具发现、会话隔离、校验、错误处理和记录。此前的通信测试实测了四个配置模型的生成与搜索，以及 Hydrogen 和 Carbon 的续接与 `fresh`。证据反馈与独立审查属于协作规则，其科研效率、结论质量和模型互补性仍需通过具体任务评估。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -X utf8 tests/smoke_test_models.py
```

第二条命令默认离线检查当前部署。显式传入 `--live` 才会调用 Gemini，可能计费。可用 `--model research --no-search` 限定模型并关闭搜索，用 `--output .venv/model-test-results.json` 保存本地明细。
