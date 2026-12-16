# Goal Loop 4.7.11 执行架构

[中文交互图](goal-loop.html) · [English diagram](goal-loop.en.html) · [中文图稿](src/goal-loop.json) · [English source](src/goal-loop.en.json) · [校验索引](checks.json)

下载或克隆仓库后，用浏览器打开对应的 HTML。图面可离线查看。点击节点查看职责、触发条件和源码行号，打开 GitHub 上的源码需要联网。两张图都引用 [4.7.11 实现提交 `0acf63e`](https://github.com/samirliu/goal-loop/commit/0acf63e9582731d4b7419e4df0fbcf8ad486b2a4)。架构图、截图和说明在后续文档提交中生成，这样图中的源码链接可以固定到真实的 Git 提交。

[![Goal Loop 执行主循环、独立审阅、目标内方法试用与离线试验](goal-loop-preview.png)](goal-loop.html)

## 从一个目标看执行过程

假设目标是修复一张排班表，要求修改前后各运行一次现有检查。阅读中间的执行路径，再沿下方的箭头回到 Loop。右上角的离线分支需要独立启动。

| 环节 | 谁执行、何时推进 |
| --- | --- |
| 原请求与账本 | 普通目标可从 Claude Code、cc-haha 或 Codex 进入。cc-haha 的登记桌面目标带有预先批准的范围和检查。宿主优先执行管理命令。普通目标用 `resume` 恢复绑定，用 `resume --run` 继续工作。`clear` 在仍有工作者时先等待，之后归档账本并保留项目文件。[宿主入口](../../scripts/goal_host.py) · [管理和恢复](../../scripts/goal_commands.py) |
| 合约与校准 | 普通目标把原要求写入验收项。明确指定修改前后的命令时，批准前要核对它是否已写入合约。新建产物的自编检查如果只看到文件缺失，或者与新产物矛盾，可能需要先校准。明确声明的 `initial: fail` 可以保留预期失败，最终仍须通过。[起草、批准与检查](../../scripts/goal_context.py) |
| Loop 与宿主执行 | 控制器选择当前可执行的一步。这个例子要先取得原始排班表上的检查证据，再允许修改。已有符合条件的原生命令记录可以证明初版，批准前的试跑单独记账。默认由宿主执行。按节点派给另一模型时须有可信路由、可用能力和显式接入的驱动器。待返回的工作沿用原票据。[动作优先级](../../scripts/goal_feedback.py) · [模型路由](../../scripts/goal_model_route.py) · [派发和复验](../../scripts/goal_delegate.py) |
| Evals 与独立审阅 | 原命令复验修改后的版本。即使排班约束检查通过，仍可能遗漏原文中的排序条件。需要审阅且已就绪时，独立审阅者按票据取得材料。通过项缺少文件依据时，可只重审对应原文，允许撤回通过判定。缺陷回到修复，缺证回到取证。[审阅判定与补证](../../scripts/goal_quality.py) |
| Metrics 与 Evolve | 比较同组用例的失败项和退化项。失败持续减少支持继续，重复失败可以触发诊断。仅在本目标仍有可比工作、效果可测且能回退时试用方法。区分真实采用和后续复用，依据实际动作和原检查记账。方法退化时撤回并复验。[观测与决策](../../scripts/goal_feedback.py) · [局部方法](../../scripts/goal_methods.py) |
| 原 Gate | 普通目标提交当前版本，原审计和 Gate 核对已声明检查、证据及必需审阅。登记桌面目标还要核对原生终态、最终文件和 Gate 摘要。[原 Gate](../../scripts/goal_gate.sh) · [桌面结算](../../scripts/goal_delivery.py) |

## 离线评估和隔离试验

交付后，维护者可用 `loop-history` 和 `loop-score` 复盘。开发工具还可把原生工具回执、审阅票、实际动作和独立验收连在一起。合格交付需要原 Gate 和独验都成立，零接手交付还要求无额外权限请求和接手。缺少证据时保留未知。[执行历史](../../devtools/evaluate_delivery.py) · [逐决策取证](../../devtools/autonomy/episodes.py) · [评分](../../devtools/autonomy/evaluate.py)

[普通目标效率试验](../../devtools/autonomy/README.md#measure-one-ordinary-efficiency-change)由维护者另行授权。同一构建上至少两份独立合格交付暴露同类损失，才可提名干预。试验冻结任务、验收和保护样例，核对实际动作改变、每份合格交付耗时至少降低 10% 和各项质量保护。缺回执或等待授权时暂停派发。即使合格，试验也不会自动替换在用插件。仓库中[六项试验配置](../../assets/ordinary-advice.json)均为空。[候选资格](../../devtools/autonomy/actions.py) · [隔离执行](../../devtools/autonomy/improve.py)

- [审阅交接与校准实测](../evidence/ordinary-review-handoff.md)记录了三笔自拟 cc-haha 实测。另一个配对试验在第 12 笔等待授权，五对完整结果未显示提速。两批分别统计。
- [前两轮效率试验](../evidence/ordinary-decision-efficiency.md)记录了逐决策归因、候选验证和保留原方案的依据。开发构建的业务数据保留原指纹。
- [持续改进和多模型调度设计](continuous-self-improvement.md) · [阶段验收](../evidence/objective-v23-acceptance.md) · [隔离自用试验](../evidence/objective-improvement-panel.md)
- [单目标执行设计](goal-execution.md) · [方法证伪与收益计量](goal-execution-ams.md) · [继续、停止与纠偏](goal-execution-autonomy.md) · [执行评审](goal-execution-review.md) · [历史评估](assessment.md)

## 复核与重建

在仓库根目录运行 `python3 -B docs/architecture/source_revision.py`。该命令只读核对版本、图稿、源码摘要、HTML、预览图和 README 引用，再输出图中的提交号。要重新生成交互图，需有该提交的 Git 历史和本机 Archify。用下列命令依次构建，两次交付使用不同的检查目录。

```sh
archify="$HOME/.codex/skills/archify/bin/archify.mjs"
review="$(mktemp -d)"
for name in goal-loop goal-loop.en; do
  node "$archify" finalize architecture \
    "docs/architecture/src/$name.json" "docs/architecture/$name.html" \
    --repo-root . --quality showcase --out-dir "$review/$name" --json || exit 1
  node "$archify" visual-check "docs/architecture/$name.html" \
    --require-provenance --summary --out-dir "$review/$name/visual" || exit 1
done
```

两张 README 预览图均来自 1440 × 900 浅色浏览器截图。校验索引记录原图摘要、裁剪范围和分发文件摘要。更新代码后，先提交相关实现，再校准两张图的源码行号并更新其 `meta.repository.revision`。重新生成 HTML、截图和索引后复核。
