# v23 第 5 项单笔交付

2026-12-06。cc-haha 使用 `MiniMax-M3.1-Flash` 提交一次，交付了一个供发布人员使用的离线证据包校验工具。原 Gate 通过，封存的独立验收 6/6 通过。首次提交至交付回执就绪 **154.09 秒**，额外接手 **0 次**。[交付工具](../../devtools/verify_evidence_bundle.py) · [登记、原 Gate、独立验收程序和评分回执](v23-step5-verifier.zip)

## 委托和来源

用户授权在缺少原始委托时自行拟题。本次使用仓库的 v23 评分证据包，委托主模型写一个 Python 标准库命令。从压缩成员的原始字节重新计算 SHA-256，输出通过的文件数，以及缺失、变化和多出的文件名。这三组名称按字典序排列，完全一致时退出 0，有差异时退出 1。

执行前，仓库开放工单为 0。已登记的桌面项目中，唯一仍显示活动的历史计数任务已有原生中断和独立裁决。同构建已有的四条开发回放登记保留在原开发档案。本次委托由评估方在当前轮次拟定，已在提交前登记为 `experiment`。本轮同构建新增线上试验 1 笔、合格 1 笔。**来自既有业务的三笔试用进度为 0/3，前 20 笔正式发布进度为 0/20。** 下一笔可计入既有业务的委托，需要能指向试验前尚待交付的原消息或工单，以及相应的项目和授权范围。

## 原件和逐项结果

| 核对项 | 结果 |
| --- | --- |
| 冻结构建 | 从本次实际加载的插件缓存目录运行 `goal_install.py fingerprint`，提交前和结算后均为 `046da134d0ad4b120a30793c74e6d02b7d84204ebd39f9452a0ceeaa37582e31`。时限沿用普通委托的不限时设置。 |
| 会话和首次提交 | 会话 `4a358140-54de-4e57-bef1-8b255cb2c38f`。首次提交 `0c00cf3a5e31e6b6e0731ad919816594dd976531223be818736b2c877e84accf`。控制 run 为 `25fd020055a54689ab26888ea029bc6d`。原生请求与登记匹配 1/1。 |
| 模型与接手 | 原生主会话回复记录为 `MiniMax-M3.1-Flash`，独立模型审阅席记录 0 份。原生观察日志中任务消息 1 条，权限请求、权限应答和追加用户消息各 0 次。 |
| 原 Gate | Audit 和 Gate 均退出 0，`completion_verified=true`。产物版本为 `v2-0ca0e576ae8b749d5d98775ee6b7338413134f24b68096a6dbde101175490282`。交付脚本 SHA-256 为 `b6f7aac3472dd824d62adcab26322c6817c9c47cd912b0aeb3bb95912ff9dfb7`。 |
| 实际耗时 | 首次有效业务工具返回于提交后 5.20 秒，原生回答于 149.03 秒，原 Gate 和交付回执就绪于 154.09 秒。 |
| 策略 | 本次隔离项目没有另外授予学习权限，也没有匹配的试用票。策略触发、采用及收益均待证。 |

提交前，在执行项目外固定了独立验收程序、六个输入包的 SHA-256、期望 JSON 和退出码。验收从新的空目录调用交付脚本，核对输出、退出码及目录中是否出现解压文件。发布到仓库的脚本与过原 Gate 的最终文件逐字节一致。

| 独立输入 | 应核对通过的文件数 | 其余预期 | 退出码 | 裁决 |
| --- | ---: | --- | ---: | --- |
| 仓库 v23 评分证据包 | 33 | 三个差异列表均为空 | 0 | 通过 |
| 含子目录、中文文件名、二进制与空文件的完整包 | 5 | 三个差异列表均为空 | 0 | 通过 |
| 仅缺文件 | 3 | 列出两个缺失文件 | 1 | 通过 |
| 仅内容变化 | 3 | 列出两个变化文件 | 1 | 通过 |
| 仅多出文件 | 5 | 列出两个新增文件 | 1 | 通过 |
| 三类差异同时存在 | 3 | 缺失一个、变化一个、多出两个 | 1 | 通过 |

从仓库根目录直接使用或重跑独立验收。最后一行会打印每个输入的实得和期望结果。

```bash
python3 devtools/verify_evidence_bundle.py docs/evidence/v23-metrics-replay.zip
evidence=$(mktemp -d)
unzip -q docs/evidence/v23-step5-verifier.zip -d "$evidence"
python3 -I "$evidence/independent/grade.py" devtools/verify_evidence_bundle.py
```

本机完整原生记录位于 `~/.local/state/goal-loop/v23-step5-8R0QIw4L/`。归档的 `native-model-evidence.json` 给出原生会话文件、消息 ID 和观察日志摘要。`original-gate.json` 给出终验命令、状态及产物版本。`independent-result.json` 和 `acceptance.json` 将逐项裁决绑定到同一提交与交付物。下列命令用首次登记和原生终态复算正式窗口与试验窗口。

```bash
archive="$HOME/.local/state/goal-loop/v23-step5-8R0QIw4L"
python3 -B devtools/evaluate_delivery.py loop-score "$archive/scored-window.json" --intake "$archive/intake"
```
