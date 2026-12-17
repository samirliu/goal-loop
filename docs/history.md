# 历史证据与分发

默认插件和独立 skill 携带运行资源、当前说明及可运行示例。源码仓库还保留公开的历史报告、日志、快照及压缩归档。历史结论适用于各自的冻结版本。

## 4.7 目标执行实测

[单目标控制器改造验收](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/agentic-loop-next-acceptance.md)记录统一决策、证据绑定、方法归因、隔离改进边界与真实运行限制。[审阅交接与校准](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/ordinary-review-handoff.md)记录了三笔独立普通目标实测和另一批因授权等待中断的试验。[逐决策效率试验](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/ordinary-decision-efficiency.md)记录两批配对结果。实测结果属于报告中列明的构建，部署后复验需要使用新构建的指纹。

[4.7.10 隔离自用试验](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/objective-improvement-panel.md) · [4.7.9 执行自主性验收](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/goal-execution-autonomy.md) · [权限与审阅复测](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/ordinary-review-followup.md)

当前版本的中英文架构图随包提供。源码仓库另有单目标执行规格和冻结业务样例。跨场景实测报告保留了各构建的零接手交付、限流、权限中断和未关 Gate 的任务。更早的 v23 桌面三笔交付归属构建 `04508095…`。[中文交互图](architecture/goal-loop.html) · [English diagram](architecture/goal-loop.en.html) · [跨场景收尾](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/cross-business-close.md) · [运费结算双宿主验证](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/goal-local-source-reuse.md) · [v23 验收记录](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/v23-acceptance.md)

4.6.x 图稿和早期的一次性实施计划可在旧提交中查阅。[封存架构目录](https://github.com/samirliu/goal-loop/tree/aace7dfa0f22d4e6952a4e77e65dae4723195f23/docs/architecture) · [早期实施计划](https://github.com/samirliu/goal-loop/tree/aace7dfa0f22d4e6952a4e77e65dae4723195f23/docs/superpowers)

源码仓库和历史包的 `docs/evidence/` 目录提供跨场景逐笔结果 `cross-business-close.md`、双宿主方法复核 `goal-local-source-reuse.md` 和结构化运费摘要 `goal-local-source-reuse.json`。精简安装包可使用上方在线报告。

常用证据入口：

- [策略提案、退化撤回与修复](https://github.com/samirliu/goal-loop/tree/main/docs/evals/agent-evolution)
- [合格路由的实际消费与成本](https://github.com/samirliu/goal-loop/tree/main/docs/evals/qualified-routing-20261114)
- [执行闭环与研究成本](https://github.com/samirliu/goal-loop/blob/main/docs/deepening-execution.md)

在完整源码仓库中导出独立历史包，保留仓库相对路径：

```bash
python3 -I scripts/goal_install.py history --output /ABS/goal-loop-history
```

需要离线同时阅读运行说明与历史资料时，显式构建完整插件：

```bash
python3 -I scripts/goal_install.py plugin --output /ABS/goal-loop-complete --with-history
# 独立 skill 同样支持 --with-history。
```

精简包不自动下载历史资料，也不能凭空导出未携带的归档；上述操作须从完整源码或完整包执行。
完整包内的历史索引是 `docs/evals/README.md`。独立历史包用于研究，不是可安装插件。
历史包按 `assets/history-files.json` 导出，并携带版本、许可证和清单；精简运行包按 `assets/install-files.json` 构建；
两份数据清单互不重叠。历史证据不因精简分发而删除或改写。

临时复跑、未发布的历史试验和原始宿主日志保存在仓库外。部分旧报告以文件路径标明当时的本机证据位置，发布范围以历史清单为准。
