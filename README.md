# Dual-Physicist

在 Windows 的 VS Code Codex 中开展理论物理协作。Codex 组织研究、独立检验推导并维护项目文件。Gemini 提出机制、审查论证、请求验证及参与写作。双方的主张由可复核证据支撑，研究者决定方向和预算。

数据流为 **VS Code Codex → 本地 stdio MCP → Google Gen AI Python SDK → Gemini Developer API v1 Interactions**。服务器由 [gemini_mcp.py](gemini_mcp.py) 启动，加载 [gemini_physicist.md](gemini_physicist.md)，提供一个工具 `gemini_collaboration / gemini_collaborate`。多轮交流通过 `previous_interaction_id` 接续。项目文件与每个课题的本地记录由项目自行保管。 [Google Interactions API](https://aistudio.google.com/docs/interactions-overview) · [Google Python SDK 3.6.1](https://github.com/googleapis/python-genai/releases/tag/v3.6.1)

## 安装与注册

在工具目录运行以下 PowerShell 命令。使用 Python 3.11 或以上和 [requirements.txt](requirements.txt) 中的固定依赖版本。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

让启动 VS Code 的进程环境包含 `GEMINI_API_KEY`。可通过 Windows 的用户环境变量设置，或由已有的密钥管理方式在启动时注入。更新变量后退出所有 VS Code 窗口并重新启动，使 Codex 继承新值。以下命令只检查当前 PowerShell 是否有非空密钥。

```powershell
-not [string]::IsNullOrWhiteSpace($env:GEMINI_API_KEY)
```

在 `~/.codex/config.toml` 中使用一个同名 MCP 表。将路径改为实际安装位置。项目专用注册也可放在可信项目的 `.codex/config.toml`，使用其中一种位置即可。TOML 单引号路径会保留反斜杠。在已有文件中编辑对应表，保留其他顶层配置的作用域。 [Codex IDE MCP 配置](https://learn.chatgpt.com/docs/extend/mcp?surface=ide) · [Codex 配置参考](https://learn.chatgpt.com/docs/config-file/config-reference)

```toml
[mcp_servers.gemini_collaboration]
command = 'C:\path\to\dual-physicist\.venv\Scripts\python.exe'
args = ['C:\path\to\dual-physicist\gemini_mcp.py']
env_vars = ["GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_THINKING"]
startup_timeout_sec = 20
tool_timeout_sec = 240
```

仅将变量名放入 `env_vars`，密钥值由进程环境提供。配置保存后，使用 Codex 齿轮菜单的 MCP Servers 查看注册。需要重载配置时重启扩展或运行 **Developer: Reload Window**，然后开启新的 Codex 会话。若刚调整环境变量，则完全退出并重新启动 VS Code。PowerShell 中可用 `codex.cmd mcp list` 检查同机 CLI 看到的注册项。 [Codex IDE MCP 配置](https://learn.chatgpt.com/docs/extend/mcp?surface=ide)

## 启用科研项目

1. 在 VS Code 打开科研项目根目录。将 [项目 AGENTS.md 模板](templates/AGENTS.md) 复制到根目录的新 `AGENTS.md`。已有文件时只合并所需协作条款。
2. 按需使用 [context.md](templates/context.md) 和 [memory.md](templates/memory.md) 初始化 `research/context.md` 和 `research/memory.md`，保留已有科研记录。

### 聊天指令示例

> 只用 Codex 推导开边界下的有限尺寸修正，并检查二聚体极限。

> 请调用 Gemini 独立审查这个命题。给它模型、假设和完整证明，使用 fresh，关闭搜索。你核查它提出的反例。

> 开启两轮双物理学家讨论。首轮各自提出可能机制。接下来以四格点精确对角化结果区分候选机制，再把结果反馈给同一 Gemini 会话。

新研究问题用独立会话。持续讨论时保存首轮返回的 `session_id`，后续围绕证据沿用该标识。开放性研究约每 2–3 轮复盘证据和分歧，重大转向或预算变化由研究者决定。正式写作用独立会话，仅提供核查过且允许传输的材料。

## 工具参数

| 参数 | 用法 |
| --- | --- |
| `message` | 本轮科研问题、相关定义、假设及证据。科研正文使用 Markdown 和 LaTeX。 |
| `project_dir` | 当前科研项目的绝对根路径。 |
| `session_id` | 项目内的会话标识，可使用服务器生成的标识。 |
| `context_policy` | 默认为 `auto`。省略标识时新建，提供已完成会话的标识时接续，提供未使用的标识时创建命名会话。 |
| `file_paths` | 显式授权的 UTF-8 文本或 PDF 文件列表。接受项目内相对路径及绝对路径，经路径与文件类型检查。 |
| `search` | 默认 `auto`，与 `off` 一样保持关闭。获准使用 Google Search Grounding 时显式设为 `on`。 |
| `mode` | `discussion` 交换证据，`explore` 提出机制，`critique` 独立审查，`knowledge` 了解领域和文献线索，`write` 写作。 |
| `model` | 选择 `economy`、`fast`、`research`、`deep`，或填写确切的 Gemini API 模型 ID。 |
| `thinking` | 覆盖本轮思考等级。工具在提交前核对模型是否支持该等级。 |
| `max_output_tokens` | 单次生成上限，默认 8192，允许 32–65536，思考 token 也计入上限。 |

| 显式会话策略 | 效果 |
| --- | --- |
| `new` | 新建会话。若提供标识，该标识必须尚未使用。 |
| `continue` | 接续指定会话中最近成功的 Interaction。要求已有可接续的会话。 |
| `fresh` | 创建独立、可保存和接续的会话。即使传入旧标识，也会返回新标识并保留原会话。 |

## 模型选择

Codex 依据任务难度、科研价值和错误代价选择模型。普通辅助任务可用 `economy` 或 `fast`，常规科研可用 `research`，关键理论任务可在获得付费授权后直接用 `deep`。同一 `mode` 可以使用不同模型。Codex 能直接完成的任务可以省去 Gemini 调用。 [项目协作规则](templates/AGENTS.md)

| 别名 | API 模型 ID | 默认 `thinking` | 支持的等级 |
| --- | --- | --- | --- |
| `economy` | `gemini-3.1-flash-lite` | `low` | `minimal`、`low`、`medium`、`high` |
| `fast` | `gemini-3.8-flash` | `medium` | `low`、`medium`、`high` |
| `research` | `gemini-4-hydrogen` | `high` | `low`、`medium`、`high`、`xhigh` |
| `deep` | `gemini-4-carbon` | `high` | `low`、`medium`、`high` |

别名映射和校验表集中在 [model_routes.toml](model_routes.toml)。更改别名中的 `model` 或 `thinking` 后，下轮调用会读取新配置。若添加模型，先在 `thinking_levels` 中登记其官方支持的等级，再把别名指向该 ID。直接传入表外的确切模型 ID 时，省略 `thinking` 和 `GEMINI_THINKING` 可使用 Google 端默认值。 [Google 思考配置](https://aistudio.google.com/docs/thinking#thinking-levels) · [Gemini API 价格](https://aistudio.google.com/docs/pricing)

新会话的模型依次取单次 `model`、`GEMINI_MODEL`、`research`。思考等级依次取单次 `thinking`、`GEMINI_THINKING`、别名默认值。直接指定模型 ID 时，若指向该 ID 的别名有唯一默认等级，则沿用它。用 `continue` 接续时保留此前的模型 ID，可以逐轮调整受支持的 `thinking`。若需换模型，用 `new` 或 `fresh` 新建独立会话，由 Codex 提供获准外发的必要研究背景。原会话继续保存，两者共用同一项目的 Memory。指定模型的错误、超时和额度不足会按实际状态报告。 [Google Interactions 会话](https://aistudio.google.com/docs/interactions-overview#server-side-state)

例如在聊天中说「请用 `model=fast`、`thinking=low` 初筛这些文献」或「请用 `model=gemini-4-hydrogen`、`thinking=xhigh`，开启独立会话审查这个证明」。Carbon 仅提供付费层，当前非流式单跳最多生成 32,768 token，包含思考。 [Carbon 模型与价格](https://aistudio.google.com/docs/models/gemini-4-carbon) · [Google 输出限制](https://aistudio.google.com/docs/thinking#token-limits)

## 文件、记录与恢复

将必要且获准传输的材料列入 `file_paths` 或摘录到消息。程序检查项目边界、符号链接及 Windows 重解析点、敏感路径和文件类型。附件上限为 8 个，UTF-8 文本合计 512 KiB，PDF 合计 4 MiB。凭据检查依据常见格式，PDF 的压缩内容需要事先审查。Google Search 的授权涵盖本轮材料和续接的上下文，保密研究使用 `search="off"`。使用搜索时，Google 可能根据请求生成多条查询并返回来源信息，文献引用由 Codex 核查原始出处。 [Google Search Grounding](https://aistudio.google.com/docs/google-search) · [Google Interactions 数据保留](https://aistudio.google.com/docs/interactions-overview#data-storage-retention)

每个会话的记录位于科研项目的 `research/discussions/<session_id>/`。

- `discussion.md` 保存实际发送的科研消息与 Gemini 可见的回答，供直接阅读。
- `session.json` 保存实际请求的模型 ID、Thinking Level、Google 返回的模型标识和调用状态。原始 `usage` 保留 API 返回的输入、输出、思考、缓存和工具用量字段。`tool_calls` 统计响应里可见的工具调用步骤，另存搜索查询与来源。可见步骤和查询数量可能与计费数量不同。历史附件以 SHA-256 核对归档版本。 [Interactions 用量字段](https://aistudio.google.com/api-reference/interactions-api/create-interaction#response) · [Google Search 计费](https://aistudio.google.com/docs/google-search#counting-billed-search-queries)
- 科研报告可以保存在同一讨论目录，记录双方贡献、独立核验、共识、学术分歧和相关证据。阶段成果和状态更新写入项目 `research/memory.md`。

续接使用 Google 端保存的 Interaction。云端标识过期或失效时，先检查本地讨论和证据，整理有效的定义、推导与未决问题。用 `new` 新建接续会话，引用原记录及证据版本。对读超时或其他结果未确认的请求，先核查状态再决定是否再次调用。 [Google Interactions 数据保留](https://aistudio.google.com/docs/interactions-overview#data-storage-retention)

每个会话最多 8 次 API 尝试，包含失败和重试。单次工具调用最多尝试两次。明确可重试的 HTTP 429 或连接失败才会触发一次有限重试。SDK 每次尝试的超时设为 90 秒。调用预算用于限制请求次数，具体费用以 Google 的计费和用量为准。

## 验证与回滚

本地测试使用 mock 验证多轮接续、隔离、错误及日志，并以 stdio 连接实际 MCP 进程检验工具发现和参数校验。运行 `.\.venv\Scripts\python.exe -X utf8 tests/smoke_test_models.py` 可离线检查当前部署。显式添加 `--live` 才会调用 Gemini 并产生可能的费用。可加 `--model research --no-search` 限定模型并关闭搜索。付费测试报告 `MODEL_TEST_REPORT.md` 和讨论记录供本地查阅。调试明细可通过 `--output .venv/model-test-results.json` 写入已忽略的虚拟环境目录。

恢复旧系统时，以带时间戳备份中的 `manifest.json` 为准。用虚拟环境的 Python 运行备份内的 `dual_physicist_migrate.py rollback <备份绝对路径>`。回滚脚本核对当前文件和备份哈希，再恢复旧目录和注册。若迁移后另有配置编辑，按清单只回填 Gemini 相关表和规则。重载 Codex 后核对 MCP 注册和工具发现。
