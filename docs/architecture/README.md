# Goal Loop 4.7.13 执行架构

主图：[中文交互图](goal-loop.html) · [English diagram](goal-loop.en.html) · [中文图稿](src/goal-loop.json) · [English source](src/goal-loop.en.json)

专项图：

- [统一执行决策架构](agentic-loop-next.html) · [SVG](agentic-loop-next.svg) · [图稿](src/agentic-loop-next.json) · [说明](agentic-loop-next.md)
- [目标对齐与递归改进架构](goal-alignment.html) · [SVG](goal-alignment.svg) · [图稿](src/goal-alignment.json) · [说明](goal-alignment.md)

校验索引：[checks.json](checks.json)

下载或克隆仓库后，用浏览器打开对应的 HTML。图面可离线查看，点击节点可查看职责、触发条件和源码行号；打开 GitHub 上的源码需要联网。四张图都固定到 [4.7.13 实现提交 `6fb2b39`](https://github.com/samirliu/goal-loop/commit/6fb2b39a8d9b4c7852270ed0d075306fc5b097db)，并由只读摘要检查确认图稿、HTML、SVG、预览图和源码引用一致。

[![Goal Loop 执行主循环、统一决策、独立审阅、目标内方法试用与离线试验](goal-loop-preview.png)](goal-loop.html)

## 从一个目标看执行过程

假设目标是修复一张排班表，要求修改前后各运行一次现有检查。阅读中间的执行路径，再沿下方的箭头回到 Loop。右上角的离线分支需要独立启动。

| 环节 | 谁执行、何时推进 |
| --- | --- |
| 原请求与账本 | 普通目标可从 Claude Code、cc-haha 或 Codex 进入；cc-haha 的登记桌面目标带有预先批准的范围和检查。所有入口只把可归属的事实送入同一个控制器，并投影同一份决定。宿主优先执行管理命令；普通目标用 `resume` 恢复绑定、用 `resume --run` 继续工作。`clear` 在仍有工作者时先等待，之后归档账本并保留项目文件。[宿主入口](../../scripts/goal_host.py) · [管理和恢复](../../scripts/goal_commands.py) |
| 合约与校准 | 普通目标把原要求逐项写入验收项，登记目标沿用原授权范围。明确指定修改前后的命令时，批准前要核对它是否已写入合约。新建产物的自编检查如果只看到文件缺失，或者与新产物矛盾，可能需要先校准。明确声明的 `initial: fail` 可以保留预期失败，最终仍须通过。[起草、批准与检查](../../scripts/goal_context.py) |
| Loop 与宿主执行 | `goal_feedback.decide` 按当前控制状态、产物版本、检查和回执选择一个业务意图。这个例子先取得原始排班表上的证据，再允许修改。宿主只投影当前决定；模型路由和委派只能收窄执行方式或沿用原票，不能另选目标。按节点派给另一模型时须有可信路由、可用能力和显式接入的驱动器。[唯一决定](../../scripts/goal_feedback.py) · [模型路由](../../scripts/goal_model_route.py) · [派发和复验](../../scripts/goal_delegate.py) |
| Evals 与独立审阅 | 原命令复验修改后的版本，回执绑定决定、产物与调用来源，并结算上一决定。即使排班约束检查通过，仍可能遗漏原文中的排序条件。需要审阅且已就绪时，独立审阅者按票据取得材料；通过项缺少文件依据时，可只重审对应原文。方向复核使用独立用途和回执，默认关闭，且不能充当交付判词。[审阅判定与补证](../../scripts/goal_quality.py) |
| Metrics 与 Evolve | 比较同一组义务与输入下的失败项和退化项，并把决定依据、实际动作与后继验收分开保存。仅在本目标仍有可比工作、效果可测且能回退时，为当前主项和工作单元试用方法。真实工具动作证明使用和复用，后继原检查确认收益；退化时撤回并重新复验。[观测与决策](../../scripts/goal_feedback.py) · [局部方法](../../scripts/goal_methods.py) |
| 原 Gate | 普通目标提交当前版本，原审计和 Gate 核对已声明检查、证据及必需审阅。登记桌面目标还要核对原生终态、最终文件和 Gate 摘要。方向审阅、方法收益和离线评分均不能替代原 Gate。[原 Gate](../../scripts/goal_gate.sh) · [桌面结算](../../scripts/goal_delivery.py) |

## 专项架构图

- [统一执行决策架构](agentic-loop-next.html)：说明原始目标、契约、统一状态、唯一决定、宿主执行、验证、度量与终局如何协作，以及为什么普通视图、登记回调、Codex、委派和协作不能各自再选一个动作。
- [目标对齐与递归改进架构](goal-alignment.html)：拆解贯穿全过程的义务核对、按需方向审阅、方法试用、等待恢复和版本边界。普通路径由规则与控制器完成；独立方向审阅能力已完成但默认关闭，真实自动采用仍停在 E0/E1。

## 离线评估和隔离试验

交付后，维护者可用 `loop-history` 和 `loop-score` 复盘。开发工具把原生工具回执、审阅票、决定前快照、实际动作和独立验收连在一起。合格交付需要原 Gate 和独验都成立，零接手交付还要求无额外权限请求和接手；逐决定盲评、方向意见与交付判词、方法收益分开统计。缺少证据时保留未知。[执行历史](../../devtools/evaluate_delivery.py) · [逐决策取证](../../devtools/autonomy/episodes.py) · [评分](../../devtools/autonomy/evaluate.py)

[普通目标效率试验](../../devtools/autonomy/README.md#measure-one-ordinary-efficiency-change)由维护者另行授权。同一构建上至少两份独立合格交付暴露同类损失，才可提名干预。试验冻结任务、验收和保护样例，核对实际动作改变、每份合格交付耗时至少降低 10% 和各项质量保护。缺回执或等待授权时暂停派发。共享源码采用另有版本血缘、实际加载、触发、后继成功与撤回边界；没有证据时保留父版，任何试验都不会自动替换日常插件。[候选资格](../../devtools/autonomy/actions.py) · [隔离执行](../../devtools/autonomy/improve.py) · [版本血缘](../../devtools/autonomy/lineage.py)

- [审阅交接与校准实测](../evidence/ordinary-review-handoff.md)记录了三笔自拟 cc-haha 实测。另一个配对试验在第 12 笔等待授权，五对完整结果未显示提速。两批分别统计。
- [前两轮效率试验](../evidence/ordinary-decision-efficiency.md)记录了逐决策归因、候选验证和保留原方案的依据。开发构建的业务数据保留原指纹。
- [隔离源码修复与历史选题](../evidence/isolated-source-repair.md)记录了有限范围的开发和独验。[带空格路径的实测](../evidence/isolated-source-repair.md#public-paths)说明为何还要复盘已交付任务的收尾拒绝。真实跨代采用尚未验证。
- [普通目标的历史复盘、源码提案与方法复用](../evidence/ordinary-history-recovery.md)区分维护者工作、模型提案与实际采用。[Goal Alignment 复盘与建议](continuous-self-improvement.md#alignment-review)说明控制器在什么情况下应继续、改路或停止投入。
- [从启动快照到业务验收](../evidence/isolated-source-repair.md#entry-observations)记录了审阅纠错、旧文件干扰和实验端漏记。另有[提前结束无收益空间的试验](../evidence/isolated-source-repair.md#qualified-parent)说明如何保留未执行项和原始分母。
- [单目标控制器改造验收](../evidence/agentic-loop-next-acceptance.md)记录了统一决策权、三入口兼容性、T01–T28 边界、真实运行结果、默认关闭的方向审阅、局部效率结果和 E0/E1 自用边界。[持续改进和多模型调度设计](continuous-self-improvement.md) · [上一轮阶段验收](../evidence/objective-v23-acceptance.md) · [隔离自用试验](../evidence/objective-improvement-panel.md)
- [单目标执行设计](goal-execution.md) · [方法证伪与收益计量](goal-execution-ams.md) · [继续、停止与纠偏](goal-execution-autonomy.md) · [执行评审](goal-execution-review.md) · [历史评估](assessment.md)

## 复核与重建

在仓库根目录运行 `python3 -B docs/architecture/source_revision.py`。该命令只读核对版本、四份图稿、源码摘要、HTML 内嵌证据、SVG、预览图、文档链接和中英文主图一致性，再输出图中的提交号。要重新生成交互图，需有该提交的 Git 历史和本机 Archify；每轮交付使用新的检查目录。

```sh
archify="$HOME/.codex/skills/archify/bin/archify.mjs"
review="$(mktemp -d)"
for name in goal-loop goal-loop.en agentic-loop-next goal-alignment; do
  node "$archify" finalize architecture \
    "docs/architecture/src/$name.json" "docs/architecture/$name.html" \
    --repo-root . --quality showcase --out-dir "$review/$name" --json || exit 1
  node "$archify" visual-check "docs/architecture/$name.html" \
    --require-provenance --summary --out-dir "$review/$name/visual" || exit 1
done
for name in agentic-loop-next goal-alignment; do
  node "$HOME/.codex/skills/archify/bin/export-svg.mjs" \
    "docs/architecture/$name.html" "$review/$name.svg" auto || exit 1
done
```

主架构的两张 README 预览图来自 1440 × 900 浅色浏览器截图，按 `checks.json` 中记录的裁剪范围生成；两张专项图另附最终导出的 SVG。校验索引还记录全部定义、HTML、SVG、截图和分发文件的摘要，以及四张图的源码引用数。更新代码后，先提交相关实现，再校准图稿源码行号和 `meta.repository.revision`，重新生成 HTML、SVG、截图与索引后复核。
