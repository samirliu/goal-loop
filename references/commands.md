# 目标管理命令

插件使用 `/goal-loop-host:goal-loop <command>`；独立 skill 使用 `/goal-loop <command>`。
Codex 使用 `$goal-loop <command>` 或 `$goal-loop:goal-loop <command>`。
无参数查看状态，`continue` 和 `继续` 是 `resume` 的兼容别名。`-h`、`--help` 等同 `help`。`clear` 可附带
`--project /absolute/project/path`，含空格的路径用引号括起，也支持 `--project=/absolute/project/path`。
`resume --run` 显式请求恢复后开始业务工作。其他管理子命令只接一个词，参数错误由宿主直接报告。

cc-haha 的会话启动目录与目标目录不同时，可在原目标的控制会话里输入
`/goal-loop-host:goal-loop clear --project /absolute/project/path`。宿主核对该会话与指定目标的绑定，
直接调用归档脚本，显示归档路径或具体阻塞原因，结束该次输入。clear 的成功、失败和参数错误都由宿主处理。旧控制器均已释放时，新会话也可用显式项目路径归档；已派发的 worker 仍需终态回执。

cc-haha 与 Codex 的管理命令均由原生 hook 直接处理并结束该次输入，成功、失败和无效参数都会返回宿主结果。只有显式请求 `resume --run` 且宿主恢复成功时才开始业务工作。
部分 cc-haha 桌面构建会结束该次输入，但不在聊天里显示 hook 回执。此时可在终端用下述 CLI 的 `status` 查当前状态或最近归档路径。
Codex 插件需先通过 `/hooks` 审阅并信任本插件的 hooks。
没有 hook 的宿主用 `python3 -I "${GOAL_SKILL}/scripts/goal_commands.py" COMMAND --project PROJECT`；
恢复时提供真实 `--backend` 和 `--session`。不从历史 prompt 的先后顺序猜当前身份。

| 命令 | 执行与边界 |
| --- | --- |
| status | 共享锁下读取账本，汇总目标、迭代、任务、阻塞、worker；预算取契约、runner 和继承截止的最早值。不会重跑检查或授予完成。 |
| pause | 先确认没有待恢复的账本事务；排他锁下提交暂停围栏，再把宿主会话设为暂停并请求所属 worker 取消。取消确认仍来自实际宿主 interrupt/terminal 回执。 |
| resume | 沿用 run、原请求、截止和尝试历史，可显式绑定新宿主会话。待恢复事务、过期预算和未确认的取消会阻止恢复。聊天入口直接返回恢复回执，终端 CLI 成功后还返回当前执行地图。 |
| clear | 先暂停。未终态 worker、持有锁的 runner 或策略消费者会阻止归档。完整保留旧账本、预算、证据、策略和宿主回执，业务文件不移动。 |
| check | 调用原 receipt，实际重跑 audit/Gate，保留各自输出和退出码。没有完成申报或证据过期时如实返回 NO-GO，不制造 clear 判词。 |
| recover | 调用原 recover；若 clear 中断，则完成同一次归档。恢复不运行业务检查，不重放外部副作用。 |
| doctor | 检查依赖、完整安装清单、生成入口和版本一致性；报告实施根。它不安装依赖、不修改宿主配置。 |
| help | 显示用法和兼容别名，不读写目标。 |

恢复时按原运行记录中的宿主和会话找回首次请求。后续会话的“继续完成这个目标”或命令前缀不会替换它。缺少首份请求时，只容许已知命令前缀、换行格式和首尾空白差异。仍有歧义时，恢复会在暂停当前会话或取消工作前退出。

重复恢复同一活跃控制器会保留正在执行的工作。暂停后重新绑定时，旧回合的收账提示失效。原时间或迭代预算耗尽时，resume 返回 resumed=false，可用 check 核对当前 Gate 或用 clear 归档。

能确认未派发的原生任务会在本地释放，无需等待 worker。若取消待确认，返回 rc=3 和已知的 ticket、call_id、agent_id 或 task_name。应由控制器实际 interrupt/reconcile 后重试。缺少可靠终态的已派发任务仍会阻止恢复和归档。

审批行 `approved:` 由 `stamp` 维护。若它被换成旧运行的哈希，`recover` 会以当前账本内的
盖戳记录恢复原行，`clear` 会完成同样的校验与恢复后再归档。自动恢复要求审批行以外的
契约字节完全匹配原盖戳版本。若验收命令或其他契约正文也被修改，命令会保留现场并报错。

用户已明确授权自动批准时，可在当前地图的盖戳命令末尾加 `--auto`。这条命令仍绑定原契约、计划与证据，内容变化后需要重新取图。

`control.json` 的内容或缺失标记由原不可变提交保存。暂停/恢复沿用同一提交指针，
发布后才安装文本视图；两者之间中断会拒绝进一步工作，recover 安装同一已提交围栏。
验收脚本创建、修改或删除控制状态会触发门控写入检查，不能得到 GO；被改的已管理控制状态
由原 recover 精确恢复。已有普通事务 pending 时先恢复，避免控制写入改变待恢复事务的基线。
旧清单没有 control 字段仍可读取；下一次控制器写入、管理状态提交，或对已有控制回执执行 check 时，
保留其原内容并纳入当前清单，不重置原目标和预算。

clear 在 `.goal` 目录 inode 的排他锁内移动旧运行的顶层条目到
`.goal/history/<archive-id>/`，保持锁 inode 不变。`clear-pending.json` 先记录项目、
旧 HEAD、run 和条目的设备/inode；每次 rename 后同步目录。中断时普通账本入口拒绝访问，
recover 只接受每个条目恰好位于原处或归档处，且仍是原 inode。冲突时保留现场，
不覆盖新文件。`cleared.json` 保存最近一次归档位置，历史不参与新产物指纹。
下一次目标入口重新 init 空账本，再建立新的宿主预算；旧运行的预算留在历史中。

完成申报被 Gate 拒绝，或产物已经改变时，地图重新提供 verify 和新的 close 提交。
新提交使用当前 revision 与新的 operation_id；旧请求只通过 retry-close 确认历史，
不能用旧复审自动批准新产物。最终完成继续由原 audit/Gate 判断。

## 查看循环反馈

在目标项目执行 `/goal-loop-host:goal-loop status`，或从插件目录运行下面的只读命令，将项目路径换成实际目录。有本地可测验收项的任务会返回 `loop_feedback`。排查失败时，执行当前地图的 `actions.verify.command`。工具在原检查输出之后返回 `CONTEXT: FEEDBACK`，并将该次观测写入 `.goal/evidence/verification-feedback.json`。回执绑定检查所用的产物版本，状态和新地图可以在收账前读取它。

```bash
python3 -I scripts/goal_commands.py status --project /path/to/project
bash scripts/goal_ctl.sh context --project /path/to/project
```

`open_checks` 是最近一批本地退出码或数值阈值检查中未通过的要求。`other_checks` 列出仍按契约独立验收的要求，包括人工判词和外部结果。`failing_cases` 列出检查器给出的失败用例，`regressed_checks` 标出新增失败所在的要求。`no_gain_streak` 统计连续未取得新进展的可比观测。`observations`、`measured`、`comparisons` 分别计观测总数、完整观测数和相邻可比次数。普通入口的地图给出 `artifact_current`，表明观测是否绑定当前产物。`after_change` 记录建议换路后紧接的观测中有几次可测、几次推进、几次缺测。

`action` 从首次 `repair` 到 `change-approach`、`diagnose`、`report-gap`，有已验证推进时继续修复。固定用例集合变化时，依据当前失败修复，比较记为 `incomparable`。`focus` 指出优先处理的要求、可用反例、前一次观测后的实际操作和下一次诊断。`observe` 表示还缺完整观测，`review` 表示进入原复审与验收流程。`other_checks` 列出还要独立验收的要求。登记桌面的检查工具、Stop 和 `status` 读取同一组回执，复用的回执按原编号计一次。剩余要求的单项回执足以确认停滞时，`stall_checks` 标出决定依据。

`failing_metrics` 给出失败数值、比较符与阈值。与固定阈值的差距创历史最小时，反馈可识别尚未过线的推进。`submit.bound_verdicts` 列出当前产物的有效判词，`submit.review` 列出仍要处理的独立要求。`review.coverage` 给出原请求的核对状态和已有反例。普通 Claude 目标在原生入口捕获原请求后盖戳时启用这项核对。缺口会触发 `repair-original-request`。结构化原生审阅由宿主绑定，`CONTEXT: REVIEW` 给出下一步。

确定性检查可在 stdout 的最后一行输出 `GOAL_CASES all=empty,unicode,spaces failed=spaces`。完整用例编号须唯一，失败项须来自同一套用例。全通过时用 `failed=-`。Gate 依照原退出码判定通过或失败。反馈用同一套用例的失败集合识别阶段进展和新增回退。

检查器可在 `GOAL_CASES` 前一行附上 `GOAL_DIAG {"case":"spaces","expected":"a b","actual":"a  b"}`。`case` 取本次一个失败编号，`expected` 和 `actual` 分别是最长 160 字符的字符串，整行上限是 1024 字符。换路时向模型展示这个用例及检查器观测到的值。只有用例编号时，提示模型从具体编号开始核对。

## 普通入口的审阅与交付

先执行 `verify_current` 检查保存后的产物。收到 `review.prepare_command` 时，以返回的审阅票发起独立审阅。审阅者按 READY 回执中的 `coverage_row_fields` 填写覆盖项。若 `CONTEXT: REVIEW` 含 `error`，它会指出缺失的行或字段，并提供新的审阅准备命令或当前地图。业务反例仍需修复并复验。

独立审阅通过、计划完成后，`CONTEXT: REVIEW` 返回带审阅凭据的交付 `next_command`。用一次 Bash 原样执行。手工复审且仅有 `deliver.command` 时，追加 `--review-note '<实际检查与观察>'`。需要手工策略、外部状态或未决判词时沿用地图的提交动作。

退出码 0 且原回执中 `completion_verified=true` 时，直接向用户报告。在普通 Claude 和 cc-haha 主会话中，宿主核对该次交付的原生调用、提交账本与 audit、Gate 回执后，只放行只读工具。下一条非空用户请求重新开放工具操作。

## 登记可自动验收的桌面目标

当 cc-haha 报告原会话 `failed` 或 `error`、目标仍在执行且预算未过期时，`status` 显示 `needs-resume`，并保留原账本。服务可用后用 `/goal-loop-host:goal-loop resume --run` 恢复并继续同一目标。独立检查通过但原 Gate 尚未确认时，交付仍待验收。


同一产物的单项检查通过、整组检查在该项失败时，宿主保存两次执行的决定编号、命令和失败原文。默认只记录建议。要在一个已登记目标上试用定向诊断，在其授权清单加入 `"diagnostic_trial": true`。模型会收到本次冲突记录的项目相对路径。整组检查有已验证推进时继续修复。运行中可用 `python3 -I scripts/goal_delivery.py withdraw-trial PROJECT RUN` 撤回后续提示，`RUN` 取该项目桌面回执的控制运行编号。重复撤回沿用同一记录。下次登记可省略试用字段。

项目维护者从已安装的插件目录调用 `python3 -I scripts/goal_delivery.py authorize PROJECT MANIFEST.json`。登记覆盖该目标全部验收项的项目检查，检查须可重复运行并只读业务产物。通过返回 `0`，可复验的业务不符返回 `1`，执行器或检查失效保留真实错误。`files` 列出允许编辑的项目相对路径，`inputs` 列出每条检查依赖的独立文件。`argv` 首项使用可执行文件的绝对路径。登记时冻结检查输入、可执行文件与插件构建。`seconds` 可选。提供时从首次提交计时，省略时任务不限总时长。

```json
{
  "objective": "修复命令行工具对空值的处理，达到项目回归要求。",
  "files": ["cli.py"],
  "checks": [
    {"name": "空值与默认值回归", "argv": ["/usr/local/bin/python3", "-I", "check_cli.py"], "inputs": ["check_cli.py"], "reuse": true}
  ]
}
```

在原版 cc-haha 输入一次 `/goal-loop-host:goal-loop` 加登记的目标原文。宿主在模型开始工作前绑定验收。模型使用入口提示里的 Bash 命令检查当前产物。若 Stop 的快速预检超时，插件会请模型在本会话内运行完整检查。失败后继续有据可循的修复，通过后凭原生结果运行独立检查及原 Gate。

检查的 `reuse` 默认关闭。只有可重复、无副作用、结果完全取决于已声明输入和产物的检查才设为 `true`。识别到停滞后，若所请求的检查都有当前版本的回执且失败项可定位，可在总检查和单项检查之间引用原结果。若全部检查允许复用，结算可引用本轮当前产物最近一次完整通过的登记全组回执，省去结算预检。原 Gate 在关账时实际运行全组检查。

原委托明确要求分阶段交付时，可在登记清单中加入以下字段。`requirement` 逐字摘录委托，`check` 是从 1 开始的登记检查序号，对应唯一命令。每个阶段可以有多个文件，未列入阶段的授权文件仍可自由编辑。

```json
"ordered_stages": {
  "requirement": "先验收台账，再编写公告",
  "scope": "initial",
  "stages": [
    {"files": ["ledger.csv"], "check": 1},
    {"files": ["notice.md"], "check": 2}
  ]
}
```

宿主在写后续阶段前核对前序产物版本及其单项通过回执。`initial` 在整条顺序首次完成后允许自由修订；`including-repairs` 在后续修订中继续按序验证受影响阶段。未登记顺序时，沿用普通的多文件流程。

登记任务的独立审阅票列出产物、检查命令、只读来源和冻结的过程记录。复审票还列出相对上次审阅变动的产物、反例和歧义。每张票仍需独立确认当前版本。若自动续修已达空转上限，但新版本的全部机械检查通过且尚待独立复审，本回合为它保留一次收尾审阅。当连续四个不同版本经不同原生审阅者确认各项覆盖均通过，却仍对同一冻结来源的同一句原文给出相同编号的未决歧义时，宿主向委托人报告两种读法与缺少的裁决，并保留未完成状态。仅有相似措辞、相同版本的重复审阅或还有具体失败项时，沿用正常复核。收尾审阅通过后，宿主提示结束当前回合进入 Gate，并拦下无新失败证据的继续改写。`status` 的 `settlement_seconds` 给出各结算步骤的实测秒数，`verification_source` 是用于结算预检的检查回执编号或 `fresh`。

`status` 返回原会话、剩余时间和结算状态。`.goal/evidence/host/desktop-delivery.json` 的 `payload.decisions` 保存决定编号、产物版本、检查证据、建议和观察到的下一步。`evidence` 按验收项引用复用的原回执。中断后用 `/goal-loop-host:goal-loop resume --run` 核对原会话及产物，再按原截止接续。`recover` 从已有原生回执续接中断的结算。修改目标、追加人工验收或涉及外部副作用时，走常规契约流程。

独立审阅缺少必填字段、漏评登记条款，或把实质问题写在 `findings`、`discoveries` 中时，宿主保存原始返回。沿用当前准备审阅命令即可取得补审票。票中的 R 对应原观察，C 对应遗漏条款，其余编号要求逐条说明问题属于产物缺陷、证据不足、检查缺口或已被证据排除。补审沿用原目标、契约和产物版本；已变动的引用文件需要重审。补审仍由独立审阅者执行，原 Gate 负责交付。

对已登记任务，若独立审阅把具体要求判为无法验证、引用了登记输入的原文、列出竞争解释，并说明需要谁作何决定以及条件式交付为何不可行，在该版机械检查全部通过且无其他待修缺陷时，可以直接报告交付缺口。回执保存在当前项目的 `.goal/evidence/host/` 中。
