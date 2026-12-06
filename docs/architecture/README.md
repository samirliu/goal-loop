# Goal Loop v23 交互架构

从本地源码打开 [goal-loop.html](goal-loop.html)。总图按执行顺序展示普通入口和登记桌面的任务循环。点开节点可查看说明、相关源码和对应子图。整目录保留在一起时，各子图可以离线导航。

本次架构复核列出四次交接各由谁执行、三个可复现的边界，以及三笔实机任务中模型收尾和宿主结算分别占用的时间。[架构评估与反例](assessment.md)

普通入口、总图、模块、项目策略及 Evolve 五张图采用本地实现提交 `ec455f6` 的文件与行号，其余七张图保留原实现提交 `551fc1b` 的源码引用。逐图的完整提交与产物摘要见[校验索引](checks.json)。原生桌面的实机数据使用当时已安装的构建指纹。[v23 设计与证据协议](../agentic-loop-v23.md) · [桌面收尾实测](../evidence/v23-desktop-settlement.md)

| 从哪里读 | 图上可追踪的规则 |
| --- | --- |
| [Loop 总图](goal-loop.html) | 从原请求、业务工具返回、当轮纠偏和当前证据，到原 Gate、独立评估和下一笔策略 |
| [模块与职责](system-map.html) | Claude Code / cc-haha 宿主、两种控制入口、crew、项目产物、账本与评估器的读写关系 |
| [普通执行入口](ordinary.html) | 原生首次动作绑定，盖戳，当前产物验证，审阅回执，显式 deliver 与只读收尾 |
| [登记桌面 Loop](desktop.html) | 原授权及工作票去重，全组通过后的收尾建议，Stop 续修，原生终态，独立复验与结算 |
| [Gate 和独立验收](acceptance.html) | 定量、判读和外部证据路径，版本一致性与最终交付 |
| [账本状态与恢复](ledger.html) | pending、generation、current 提交边界，原操作号重试与暂停恢复 |
| [Crew 派工](crew.html) | 冻结任务图与文件域，真实 worker 回执、单元采用及集成 |
| [Evals](evaluation.html) | 首次提交到独立交付裁决，事前盲审、允许动作、实际执行和逐决定标签 |
| [Metrics](metrics.html) | 合格、零接手、未知、真假完成、纠偏延迟、重复派工、实际耗时和发布名额 |
| [Evolve](evolve.html) | 从签名损失到影子、资格、限范围试用、采用、下一笔实际消费和退化撤回 |
| [项目级 RSI](rsi.html) | 注册与授权，H/P/E 的版本和用途，签名收件箱，后台额度和合格祖先 |
| [单目标递归活动](goal-improve.html) | 同一目标内有界试验、校准、留出与回退 |

## 读一条完整链路

1. 在 Loop 中跟随登记桌面路径。获准检查通过后，先看当前产物、原请求复审和在途工作。模型结束回复后，Stop 把任务交给结算观察者，观察者等待原生终态、复跑检查并沿原 Gate 提交。
2. 在 Evals 中沿 `submission → control_run → 交付产物` 回查独立验收。若要复核一次决定，先核对 `before_sha256` 和允许动作，再揭示建议、原生工具及结果。盲包含最多三条同范围的先前观测，运行时还可能用到更早的最佳值。
3. 在 Metrics 中检查每项分母和缺测。同构建正式窗口取前 20 笔有原件支持的业务，试验另存原成绩。正式窗口中的失败、取消、缺终态及独立裁决缺失均有记录。
4. 独立见证方从 Metrics 取出已审损失，绑定原业务票后签名入箱。Evolve 核实触发、执行、收益、近邻及独立交付后才采用。项目已登记策略时，普通首工具的成功回执、显式上下文入口和登记桌面的合格读取均可携带适用策略。后继业务请求用于核实送达，生产退化经独立监测后撤回。

## 更新图稿

编辑 `src/` 中与视图同名的 Archify JSON。改动源码引用时，使用确实包含对应实现的已提交版本。以下命令从仓库根目录生成登记桌面视图并运行源码、结构、产物和浏览器校验。

```bash
node /ABS/archify/bin/archify.mjs finalize workflow \
  docs/architecture/src/desktop.json docs/architecture/desktop.html \
  --repo-root . --quality showcase --out-dir /ABS/archify-review
```

其他视图使用各自的 `diagram_type`。同一目录的图按顺序交付。仓库跟踪编辑源、可离线打开的 HTML 和简要校验索引，完整浏览器回执及截图保存在生成环境。[交付校验索引](checks.json)
