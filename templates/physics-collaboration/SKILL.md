---
name: physics-collaboration
description: Frame useful Gemini requests for open theoretical physics problems, independent proof review, or manuscript drafting in a Dual-Physicist research project.
---

# 双物理学家协作

按当前项目 `AGENTS.md` 的协作协议处理授权、证据反馈和会话。用以下问题组织本轮 `message`，按实际课题选用。

- 探索（`mode="explore"`）：“哪些机制能解释该现象？给出竞争解释对同一个可观测量的不同预测，以及能区分它们的最小算例。”
- 独立审查（`mode="critique"`，`context_policy="fresh"`）：“找出论证中最脆弱的一步，并尝试构造满足假设的反例。如果无法构造反例，请明确检查了哪些条件。”
- 证据反馈（`mode="discussion"`，`context_policy="continue"`）：“这个检验覆盖给定参数范围。哪些主张需要放弃、收窄或保留？还缺哪项能改变结论的检验？”
- 写作（`mode="write"`）：“面向指定读者，根据给定结论与证据起草段落，保留成立条件、符号及尚未解决的不确定性。”
