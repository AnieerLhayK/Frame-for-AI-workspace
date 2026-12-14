# 工作空间工程知识库

`WORKSPACE_ENGINEERING/` 是用于设计、运行、演进和共享 AI 工作空间的可复用工程知识层。

它涵盖的内容比技能（Skill）构建更为广泛：

- 工作空间与仓库架构；
- Agent 身份、注册、权限与生命周期；
- 源、投影、数据、缓存、会话与输出边界；
- 任务路由、上下文预算与开发者接口；
- 治理、验证、报告、可移植性及发布实践；
- 技能工程（Skill Engineering）作为其中一个专业子领域。

该层是一本基于经验积累的参考手册。它不代表当前工作空间状态，不是可执行策略，不是原始链接集合，也不声称每种模式普遍正确。

## 与其他层次的关系

- `PROJECT_CONTEXT/`：当前工作空间状态、活跃记忆、任务与交接信息。
- `shared/`：本工作空间的可执行契约。
- `workspace_manifest.yaml`：机器可读的当前工作空间事实。
- `reports/`：生成或编写的工作快照。
- `WORKSPACE_ENGINEERING/`：可复用的方法论与有证据支撑的经验教训。

当这些层对当前行为描述不一致时，知识库不覆盖清单（Manifest）、策略、源代码或当前 Git 状态。

## 手册结构

本目录按经验所处的生命周期采用粗粒度分组，而不是为每一种经验都建立
一个目录。更细的经验类型和证据等级应记录在文档及知识索引中，不应继续
扩张目录树。

### 方法

- `methods/`：可复用的方法、模式、反模式与指导。
- `methods/skill_engineering/`：技能专用方法子领域。

当前方法文档覆盖通用工程姿态、架构、工作空间组织、治理、迁移、可移植性、
反模式以及知识溯源。

关于删除或简化后清理概念残留的方法与操作指南，见
[`methods/anti_patterns.md`](methods/anti_patterns.md)。

关于桌面工具的分阶段交付、服务状态证据、诊断、可移植导出及工具更新的行为验收，见
[`methods/local_tool_workbench.md`](methods/local_tool_workbench.md)。

关于表达偏好、工程质量要求、阅读辅助与按需编辑流程的分层取舍及证据限制，见
[`methods/human_facing_output_discipline.md`](methods/human_facing_output_discipline.md)。

关于新 Agent 接入的分阶段工程流程（覆盖定位分类、存储与运行边界、最小权限登记、
写护栏与技能/插件准入、受控验收晋升及持续治理），见
[`methods/agent_onboarding_workflow.md`](methods/agent_onboarding_workflow.md)。

### 规划

`proposals/` 存放尚未沉淀为稳定可复用方法的有限规划和评估。

- `proposals/public-repo-plan.md`：公开仓库发布方案。

### 证据

`evidence/` 存放已观察或验证过的经验，包括案例、实验、复盘和报告。新增
证据不需要为每个子类型建立新的顶层目录。

- `evidence/agent_registration_contract.md`：已验证的 Agent 注册案例。
- `evidence/skill_engineering_setup_report.md`：历史搭建快照。
- `evidence/commander_to_muti_ai.md`：从 Commander 到工作台的案例，包括诊断失败、
  投影以及工具更新的验收边界。

### 模板

`templates/` 存放可复用的编写结构。运行时数据包模板应放在其所属的包中，
而不是放入本知识层。

## 何时添加知识

仅在已完成的任务至少产出一项以下内容时添加条目：

1. 可复用的模式或决策框架。
2. 反复出现的反模式。
3. 真实的事件或迁移案例。
4. 经过验证或被推翻的实验。
5. 对长期风险或架构产生实质性影响的变化。

常规任务状态保留在 `PROJECT_CONTEXT/tasks/ledger/` 中。

## 完成时的回写检查

在工作空间维护任务结束时，Agent 应做出简短的知识回写决策：

- **回写**：当任务产出了可复用的方法、反模式、事件、迁移经验、实验结果或架构权衡时。
- **记录无需回写**：当任务仅改变了局部状态、应用了现有规则、刷新了报告或修复了狭窄的缺陷而未产出可复用的经验教训时。

选择最小的持久化存放位置。将操作连续性信息放入 `PROJECT_CONTEXT/tasks/ledger/`，将可复用的方法论放入本目录，仅当策略契约实际发生变化时才将可执行规则放入 `shared/`。

## 证据等级

每项新经验教训应明确其证据等级：

- **已观察到**：在真实环境中见过但尚未复现。
- **局部验证**：在本工作空间或其他受控项目中测试过。
- **重复验证**：在多个任务或环境中得到确认。
- **外部参考**：改编自被引用的来源，尚未在本环境中完全验证。
- **已退休**：为历史保留但不再推荐。

## 共享原则

编写时应让另一位 AI 工程师无需访问本机器的私有数据即可理解上下文、权衡、失败模式和验证步骤。从可共享的指南中移除密钥、私有语料材料、本地身份详情和易变的绝对路径。

外部思想仅能通过 `methods/knowledge_provenance.md` 引入。将其总结并转化为经过本地审核的工程知识；不得复制大量第三方材料或抹去其原始出处。

## 旧路径映射

以下旧路径族已在 2026-07 迁移中合并：

| 旧路径族 | 当前路径 |
| --- | --- |
| 根目录方法文档 | `methods/` |
| `skill_engineering/` | `methods/skill_engineering/` |
| `case_studies/`、`experiments/`、`reports/` | `evidence/` |
| `plans/` | `proposals/` |
