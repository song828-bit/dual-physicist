# 理论物理科研项目

这是 Dual-Physicist 的参考工作区。可按需复制文件、合并已有记录或调整目录。项目中的研究资料、进展和会话记录随课题保存，工具安装和模型配置见 Dual-Physicist 仓库的主 README。

## 项目目录

```text
research_project/
├── README.md
├── AGENTS.md
├── .gitignore
├── research/
│   ├── context.md
│   ├── memory.md
│   ├── progress.md
│   └── discussions/
│       └── _templates/
│           ├── discussion.md
│           └── report.md
├── theory/
│   ├── derivations/
│   ├── conjectures/
│   └── proofs/
├── simulations/
│   ├── scripts/
│   ├── notebooks/
│   └── results/
├── literature/
│   ├── papers/
│   ├── notes/
│   └── references.bib
└── paper/
    ├── main.tex
    ├── sections/
    ├── figures/
    └── supplementary/
```

| 位置                  | 职责                                                                                              |
| --------------------- | ------------------------------------------------------------------------------------------------- |
| [AGENTS.md](AGENTS.md) | 项目协作规则，包括模型选择、何时寻求独立意见、如何核验和回传证据。                                |
| `research/`         | 当前研究状态和讨论档案，提供跨会话继续工作的入口。                                                |
| `theory/`           | 保存探索性推导、待检验猜想和正式证明，便于追踪论证状态。                                          |
| `simulations/`      | 保存脚本、Notebook、参数和结果，使数值证据能回溯到生成过程。批量原始输出可放在 `results/raw/`。 |
| `literature/`       | 保存论文与阅读笔记，使用 [references.bib](literature/references.bib) 维护论文引用。                |
| `paper/`            | 将已核验的论证整理为[论文主文件](paper/main.tex)、各节、图和补充材料。                             |

参考布局中的空目录以 `.gitkeep` 随模板分发，可按研究需要保留。项目 [`.gitignore`](.gitignore) 默认排除真实会话记录、MCP 运行状态、下载的论文、原始批量结果和 LaTeX 构建产物。

## 协作规则与研究状态

![科研项目文件架构。AGENTS.md 提供协作规则，研究记录分为背景、长期记忆、进度与对话，推导、模拟和文献为论文提供可核验的依据。](../../assets/research-project-structure.svg)

| 记录                                           | 回答的问题                                               | 何时更新                                                                                                                                                                              |
| ---------------------------------------------- | -------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Context · [context.md](research/context.md)    | 当前研究的是哪个问题？模型、假设、记号和研究约束是什么？ | 目标、模型或定义变化时。                                                                                                                                                              |
| Memory · [memory.md](research/memory.md)       | 已有证据支持什么？哪些猜想、反例或失败经验值得保留？     | 有实质新证据或阶段结论时，写清状态、成立条件和证据出处。                                                                                                                              |
| Progress · [progress.md](research/progress.md) | 当前走到哪里？卡在哪里？下一项检验是什么？               | 研究路线、阻塞或下一步发生变化时。必要时链接 Memory 和原始证据。                                                                                                                      |
| Discussions · `research/discussions/`       | 哪一轮提出了什么问题？讨论怎样从意见走到可检验的判断？   | 收到完整文本回答后，MCP 在 `<session_id>/` 记录对话 `discussion.md` 和会话元数据 `session.json`。需要整理时可在该会话目录填写[报告](research/discussions/_templates/report.md)。 |

Codex 从工作区选择任务所需的背景、推导、计算结果和来源，只通过消息或 `file_paths` 发送获准材料。Google Search 默认开启。若本轮材料或继承的上下文未经搜索授权，显式传入 `search="off"`。

Gemini 的候选解释和审查意见先回到讨论记录。Codex 核对推导、反例、数值结果或一手文献，再与研究者判断哪些结论进入 Memory、哪些问题进入 Progress。MCP 在 `research/.dual-physicist/` 保存会话锁和最近一次调用的状态，便于检查超时等失败。[对话格式参考](research/discussions/_templates/discussion.md)

## 从猜想到论文

![科研反馈闭环。从候选解释出发，独立核验证据并回传。根据验证结果修正主张并再检验，或记录有据结论并用于论文。](../../assets/scientific-feedback-loop.svg)

这是一条可能的研究路径。不同课题可从文献、数值现象或已有证明开始，并选择适用的核验方式。记录一种推导或数值结果时，链接具体文件、输入参数和版本，可帮助后来者判断其适用范围和复现条件。

## 跨 Session 延续

1. 开启新的 Codex 会话时，从同一项目根目录进入。先用 Progress 定位当前任务，再从 Context 和 Memory 取回定义与判定依据。需要回查原始证据时，沿链接查看对应文件和 Discussions。
2. 延续同一个 Gemini 课题时，沿用项目根目录的绝对路径 `project_dir` 和工具返回的 `session_id`，设置 `context_policy="continue"`。工具根据本地元数据引用最近的成功交互，并保持该会话的模型。补充本轮证据与待判断的问题。
3. 需要独立意见时用 `fresh` 启动独立讨论，给出获准传输的问题、假设和必要证据。原会话可单独保留。要更换模型或在 `context_unavailable` 后恢复工作时，用 `new` 创建会话，从项目记录提炼必要背景，并记录新旧会话的关联。

项目中的 Context、Memory 和 Progress 可以同时服务于多次讨论。同一个 `session_id` 的续接依赖本项目记录和服务方保存的交互。结论、证据及未决问题可通过本地文件跨 Session 传递。

## 初始化自己的项目

1. 将模板中需要的内容复制到独立的科研项目根目录。已有项目可合并 `AGENTS.md` 和 `.gitignore` 的相关条目，并选取适合自己的研究记录文件。
2. 填写 Context 中的目标、模型、记号和共享范围。用 Progress 写下第一项可核验的工作。
3. 在 VS Code 中打开科研项目根目录，按项目协作规则和工具安装说明开展研究。首次收到完整回答后，保存返回的会话标识。
4. 开始写论文时，可在 `paper/` 运行 `latexmk -pdf main.tex`。正文可写在 `main.tex`，并按需用 `\input` 引入 `sections/` 下的文件。

如需在独立项目的 README 中保留这两张图，可从工具仓库的 `assets/` 复制所需 SVG 并调整图片的相对路径。
