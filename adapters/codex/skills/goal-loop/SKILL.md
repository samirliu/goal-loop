---
name: goal-loop
description: Run an explicitly requested ordinary Goal Loop objective to a frozen acceptance Gate in local Codex. Use for $goal-loop objectives and controls.
---

# 在 Codex 执行 Goal Loop

从业务项目发出 `$goal-loop <目标>`。插件内核在本文件上两级的 `runtime/`，脚本使用宿主回执给出的绝对命令。管理请求由绑定当前项目及会话的脚本执行。若收到的是管理请求而没有宿主回执，提示在 Codex 的 `/hooks` 审阅本插件 hooks、开启新会话后重试。不得让模型代为归档、改批准行或猜会话 ID。

1. 新目标需要宿主返回的 **Goal Loop / Codex** 入口回执。在项目内执行其中的取图命令。没有回执时报告插件 hooks 尚未就绪。保留原始委托、预算和当前宿主。只有用户已经授权自动批准时才加 `--auto`。
2. 使用地图里的模板写 `.goal/goal.md` 和 `.goal/work-plan.md`。用户给定验收命令时原样保留，其他要求交给独立审阅逐项核对。额外机械检查须先验证预期。签章后保留原合约，检查有误时报告具体冲突，不得自行清理或重建目标。运行地图的 `submissions.stamp.command`，实现业务成果、标记实际完成的计划项，独立执行 `verify_current`。分阶段交付时，每次 `verify_current` 已保存本次版本与结果。还有确定的失败项就先完成下一段或修复并复验，机械检查通过后再发起最终覆盖审阅。更多契约示例和能力包见 [执行协议](../../runtime/SKILL.md) 和 [验收协议](../../runtime/references/gate.md)。
3. 地图给出 `review.prepare_command` 时，运行它，将返回的 `spawn_message` 原文交给一个**全新的独立审阅者**。使用 Codex 原生 `spawn_agent`，关闭上下文继承。具名的 `collaboration.spawn_agent` 只传三个参数，将票据的 `task_name` 原样复制为任务名，将 `spawn_message` 原样复制给 `message`，设置 `fork_turns="none"`。审阅者的第一条命令是票据中的 ready 命令，它会返回完整审阅要求。等待审阅者结束。若 `wait_agent` 只提示有新消息，就调用 `list_agents` 取得其结构化终态。使用回执给出的后续命令，或重新取图。有具体缺陷就修复并重验，有补审票就用新审阅者。缺少真实终态时，报告具体缺口。
4. 地图或审阅回执给出 `submissions.deliver.ready_command` 时原样执行。其他契约按 `submissions.close` 提交本轮实际观测。只有原 audit 与 Gate 返回退出码 0 且 `completion_verified=true` 才宣布完成。运行内的反馈、方法试用及回退服从同一份验收契约。

日常命令包括 `$goal-loop status`、`check`、`pause`、`resume`、`recover`、`clear`、`doctor` 和 `help`。clear 可带 `--project` 与项目绝对路径。resume 只恢复并返回宿主回执。显式输入 `resume --run` 后，只有宿主恢复成功才沿原地图工作。
