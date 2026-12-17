# 文档索引

当前版本 **4.7.13**。从仓库 README 安装，按根 SKILL 和下列能力说明执行。插件入口由根 SKILL 生成。[English README](../README.md) · [中文版 README](../README.zh-CN.md) · [根 SKILL](../SKILL.md)

## 架构资料

4.7.13 架构图展示统一控制器、普通/登记/Codex 入口、账本恢复、合约校准、模型路由、独立审阅、目标内方法试用、原 Gate 和离线评估。交互图和截图随默认插件包提供。[中文交互图](architecture/goal-loop.html) · [English diagram](architecture/goal-loop.en.html) · [架构截图](architecture/goal-loop-preview.png) · [统一执行决策架构](https://github.com/samirliu/goal-loop/blob/main/docs/architecture/agentic-loop-next.html) · [目标对齐与递归改进架构](https://github.com/samirliu/goal-loop/blob/main/docs/architecture/goal-alignment.html) · [单目标控制器改造验收](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/agentic-loop-next-acceptance.md) · [源码仓库中的设计与复验](https://github.com/samirliu/goal-loop/tree/main/docs/architecture)

[普通目标审阅与批准前检查](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/ordinary-review-handoff.md) · [逐决策效率试验](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/ordinary-decision-efficiency.md) · [4.7.9 普通目标权限与审阅复测](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/ordinary-review-followup.md) · [4.7.8 普通目标的授权中断与审阅交接](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/ordinary-handoffs.md) · [目标执行设计](https://github.com/samirliu/goal-loop/blob/main/docs/architecture/goal-execution.md)

## 4.7.13 使用手册

| 范围 | 入口 |
| --- | --- |
| 安装、依赖、模式差异、验证 | [中文版 README](../README.zh-CN.md#安装) / [安装器](../scripts/goal_install.py) |
| 四步工作流和恢复路由 | [SKILL](../SKILL.md) |
| 在 Codex 启动普通目标 | [Codex 安装和命令](../README.zh-CN.md#在本地-codex-中使用) |
| 在 cc-haha 或 Codex 编写普通目标 | [可复制的目标模板与示例](objective-template.md) |
| status / pause / resume / clear / check / recover / doctor | [管理命令](../references/commands.md) |
| 独立审阅、交付命令与只读收尾 | [普通入口的审阅与交付](../references/commands.md#普通入口的审阅与交付) |
| 登记检查通过、Stop、原生终态和结算 | [登记桌面入口](../references/commands.md#登记可自动验收的桌面目标) |
| 验收语义与不变量 | [Gate](../references/gate.md) |
| 按原始需求选择能力 | [Packs](../references/packs/README.md) |
| 执行策略的递归改进、实际消费、反例回退 | [Improvement](../references/packs/improvement.md) / [可运行例子](../examples/recursive-improvement/README.md) |
| 目标内定向诊断、实际使用、收益与回退 | [局部试用配置](../references/packs/improvement.md#goal-local-diagnostic-trial) |
| crew、角色、宿主预算与事件 | [Crew](../references/crew.md) / [Host](../references/host.md) |
| 主账本、锁、提交身份与恢复边界 | [事务状态](transaction-state.md) |
| 可执行示例和历史压力案例 | [Examples](../examples/README.md) |
| 冻结实验、原始反例与复验范围 | [历史证据与分发](history.md) |

普通、登记和 Codex 入口都投影同一个控制器决定；`loop_feedback` 保存决定前事实、实际动作与后继结果，旧结果按原决定和原票结算。`goal_methods` 只针对当前选定主项和工作单元提案，更深的改进必须有父版的真实复用，方法只有真实使用并通过后继原检查才计数，退化时撤回并复验。批准前会核对命名的 `.goal/checks` 仪器已存在并可校准；草稿检查器自身代码故障以 `BROKEN` 返回并保持可修复，不冻结坏仪器；自编检查器出现红基线时会保持 `PENDING`，直到用 `initial: fail` 明确声明预期起始失败。`local_trial` 记录已授权诊断候选的实际使用和裁决。普通路径用确定性规则完成目标对齐，独立方向审阅能力可用但默认关闭。真实任务的结果归属实际运行构建，回放结果归属复验构建。[查看循环反馈](../references/commands.md#查看循环反馈) · [评分方法与历史记录](history.md)

## 历史资料

已有项目的策略注册、宿主迁移与回滚可查[既有功能手册](../references/rsi.md)。

- [历史资料入口](history.md)提供在线索引、独立历史包与完整离线包的构建方式。
- 源码中的 `optimization-plan-v4.1.1.md`、`p0-p1-status.md`、`deepening-execution.md`、
  `evaluation-design.md`、`deepen-2026-10-24.md`、研究笔记、`run-friction/`
  保留当时的设计、失败和结论，不能作为当前调用手册。

默认运行包由 `assets/install-files.json` 定义。随历史包发布的记录列入 `assets/history-files.json`。开发复跑与原始会话输出保存在仓库外。修改根 SKILL 后运行 `goal_install.py sync-entry`。源码回归命令见仓库 README 和 CI。
