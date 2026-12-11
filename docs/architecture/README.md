# Goal Loop 4.7.1 执行架构

从仓库根目录打开 `docs/architecture/goal-loop.html`。文件可以离线使用，节点可展开查看源码行号。README 展示同一文件的浏览器截图。

[![Goal Loop 执行、验收、反馈与目标内方法试用](goal-loop-preview.png)](goal-loop.html)

| 读图位置 | 实现及适用条件 |
| --- | --- |
| 原请求与双入口 | 普通目标支持 cc-haha、Claude Code 和 Codex。登记桌面目标由 cc-haha 核对事先批准的目标、可写文件和检查，绑定原生会话。[普通入口](../../scripts/goal_host.py) · [登记入口](../../scripts/goal_delivery.py) |
| Loop → 宿主动作 → Evals | 先推进当前验收项。需要独立判读时，审阅票绑定原条件和产物版本，具名小文件可随就绪回执交付。部分引用失效时，仍有效的独立缺证或反例继续阻塞普通目标交付。[执行地图](../../scripts/goal_context.py) · [判词有效性](../../scripts/goal_quality.py) |
| Metrics → Loop 或 Evolve | 失败集合收缩可继续，原样重复失败可换路。若同类判断还要用到、有可测的损失和可恢复的方法，才在下一单元试用。采用需要实际读写和原检查，退化时回退并复验受影响产物。[反馈计算](../../scripts/goal_feedback.py) · [方法试用](../../scripts/goal_methods.py) |
| 原 Gate → 离线评分 | 原 Gate 验证交付版本。登记桌面还须核对原生终态；原会话失败后可在原预算内恢复。离线评分核对同版独立验收、接手与收尾用时，用于维护者复盘。[交付结算](../../scripts/goal_delivery.py) · [离线指标](../../devtools/delivery_metrics.py) |

## 从实现到实测

[当前设计与实施记录](goal-execution.md)给出方法资格、退化与回退的条件。[双宿主运费结算](../evidence/goal-local-source-reuse.md)记录了目标内的实际试用与后继复用。[三场景收尾](../evidence/cross-business-close.md)逐笔列出开发实测的零接手交付、未交付和耗时差异。2026-12-10 的[设计评审](goal-execution-review.md)及更早的[v23 复核](assessment.md)保留各自的验证范围。

## 复核与重建

[图稿](src/goal-loop.json)引用控制器、宿主和评分器的实际源码。[校验索引](checks.json)保存源码修订、图稿、HTML 和截图的摘要。源码固定在只包含所引文件的 Git 快照。在 4.7.1 发布提交 `a25e836` 的检出目录运行下列命令可重建该快照。核对输出与图稿的 `meta.repository.revision` 一致。脚本使用独立 Git 索引，不影响暂存区。

```sh
python3 docs/architecture/source_revision.py
node /ABS/archify/bin/archify.mjs finalize architecture \
  docs/architecture/src/goal-loop.json docs/architecture/goal-loop.html \
  --repo-root . --quality showcase --out-dir /ABS/new-review
node /ABS/archify/bin/archify.mjs visual-check docs/architecture/goal-loop.html \
  --require-provenance --summary --out-dir /ABS/new-captures
```

首页 PNG 取浅色 1440 × 900 的浏览器实拍，以左上角 (137, 105) 为起点裁出 1152 × 612 像素的图面。裁剪参数、原截图和成品摘要见校验索引。
