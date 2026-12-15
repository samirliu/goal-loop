# Goal Loop 4.7.9 执行架构

两种语言的交互图都支持离线打开，点击节点可查看源码行号。两个版本的 README 分别使用对应的浏览器截图。[中文版](goal-loop.html) · [English](goal-loop.en.html)

**4.7.9 实现**　[单目标执行与递归改进](goal-execution-ams.md)以 4.7.8 为基线，覆盖方法证伪、收益计量、停滞换路、独立审阅和按需协作。见[分阶段验收表](goal-execution-ams.md#delivery)、[来源顺序反例](goal-execution-ams.md#repro)和[双宿主复测](../evidence/goal-execution-ams-recheck.md)。下方交互图反映 4.7.9 发布源码。

**4.7.9 · 部分验收**　[单目标执行中的继续、停止与纠偏](goal-execution-autonomy.md)复核五项 P0、P1 提案，列出[成对验收用例](goal-execution-autonomy.md#p0-3)、[开发顺序](goal-execution-autonomy.md#delivery)和[基线复现命令](goal-execution-autonomy.md#repro)。[双宿主验收记录](../evidence/goal-execution-autonomy.md)包含固定面板与未通过项。 [普通目标权限与 Codex 审阅专项](../evidence/ordinary-review-followup.md)

[![Goal Loop 执行、验收、反馈与目标内方法试用](goal-loop-preview.png)](goal-loop.html)

| 读图位置 | 实现及适用条件 |
| --- | --- |
| 原请求与双入口 | 普通目标支持 cc-haha、Claude Code 和 Codex。登记桌面目标由 cc-haha 核对事先批准的目标、可写文件和检查，绑定原生会话。管理命令和可识别的只读状态问句由宿主先处理。登记目标只接收明确指向原文件清单的同范围修正，其余变更进待审查。[普通入口](../../scripts/goal_host.py) · [登记入口](../../scripts/goal_delivery.py) |
| Loop → 宿主动作 → Evals | 普通目标把明确的修改前检查绑定初始文件，盖戳试跑单独记录。当前版本通过后提供已有的审阅步骤，缺陷或缺证继续处理。登记目标全检通过且无未决动作时，可以从工具回执进入派审。Codex 审阅票就绪后支持单文件带行号读取，连续启动失败提示报告缺证。[执行地图](../../scripts/goal_context.py) · [判词有效性](../../scripts/goal_quality.py) |
| Metrics → Loop 或 Evolve | 使用可比的观测判断进展和退化。已知权限等待和在途状态随决定保存，部分正式检查前的引导另有回执。重复失败可触发诊断或换路。凭证复用和同构行的合并修改都要从真实操作与原检查取得依据。逐次记录首次采用和后续复用。退化时回到原方法并复验。[反馈计算](../../scripts/goal_feedback.py) · [方法试用](../../scripts/goal_methods.py) |
| 原 Gate → 离线复盘 | 原 Gate 验收交付版本。登记桌面还须核对原生终态。源码工具 `loop-history` 按宿主和启动构建汇总原始提交、结算、收尾和复用。`loop-score` 对单一构建核对独立业务结果与接手情况。新方法试点的机会筛选在离线运行。[交付结算](../../scripts/goal_delivery.py) · [双宿主取证](../../devtools/evaluate_delivery.py) · [离线指标](../../devtools/delivery_metrics.py) |

## v2.3 开发实现与验证

[v2.3 通用目标执行、持续改进与多模型调度](continuous-self-improvement.md)规定了[分阶段实施顺序](continuous-self-improvement.md#delivery)。[阶段记录与未达条件](../evidence/objective-v23-acceptance.md)分别列出真实模型执行、显式接入和故障注入的结果。由[执行内核](continuous-self-improvement.md#decision)统一选择动作，宿主适配器核实并执行，监督器按需管理持续授权与恢复。[通用性验收](continuous-self-improvement.md#acceptance)覆盖账目核对、导览改善、持续归档和开放写作。

[插件自我优化](continuous-self-improvement.md#self-improvement)是首要应用。先在固定父内核上交付受验候选，再按授权另验[连续多代自用](continuous-self-improvement.md#generations)。[无需用户重启 Codex 的运行约定](continuous-self-improvement.md#runtime)要求在途任务保留原内核，新阶段才能采用兼容新版。持续批次和多模型交接的[开发驱动器](../../devtools/autonomy/README.md)需要单独授权。上面的交互图仍指向 4.7.9 发布版。

## 从实现到实测

[单目标设计与实施记录](goal-execution.md)给出方法资格、退化与回退的条件。[双宿主运费结算](../evidence/goal-local-source-reuse.md)记录了目标内的实际试用与后继复用。[4.7.5 实测](../evidence/cross-business-close.md#2026-12-12-双宿主复核与-475-发布验证)逐笔列出最终 cc-haha 构建的交付、权限中断和收尾时间，以及 Codex 的开发实测和发布包验证。较早的设计评审与复核各自标明了验证范围。[2026-12-10 设计评审](goal-execution-review.md) · [v23 复核](assessment.md)

## 复核与重建

中英文图稿都引用 4.7.9 发布提交 `f5685ea` 的源码行号。Archify 从 Git 读取该提交验证引用。在含该提交的仓库运行下列命令可重建中文版。重建英文版时，将图稿和 HTML 文件名分别改为 `goal-loop.en.json` 和 `goal-loop.en.html`。[中文图稿](src/goal-loop.json) · [英文图稿](src/goal-loop.en.json) · [校验索引](checks.json)

```sh
node /ABS/archify/bin/archify.mjs finalize architecture \
  docs/architecture/src/goal-loop.json docs/architecture/goal-loop.html \
  --repo-root . --quality showcase --out-dir /ABS/new-review
node /ABS/archify/bin/archify.mjs visual-check docs/architecture/goal-loop.html \
  --require-provenance --summary --out-dir /ABS/new-captures
```

首页 PNG 从浅色 1440 × 900 的浏览器截图裁出图面。裁剪参数、原截图和成品摘要见校验索引。
