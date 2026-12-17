---
name: goal-loop
description: |-
  Drive a goal to externally checked completion using a frozen
  acceptance contract, scoped subagent waves, and measured strategy feedback.
  Use for /goal-loop, multi-step delivery, or iterative optimization with
  objective checks. Supports resumable disk state and verifier calibration.
  Includes bounded recursive improvement of evidenced execution policies.
  Management: status, pause, resume, clear, check, recover, doctor, help.
  Not for trivial one-pass tasks or pure Q&A.
---

# Goal Loop (v4.7.13)

契约定义成功，原收账与门控验证完成。持久状态在 `.goal/`；机械参数由执行地图派生，模型负责需求、实现和实际复审。

### 新建普通目标的第一步

用 Read 读业务原件。普通入口可记录请求中具名文件的初始摘要。后续完整读取回执里的字节数、行数和摘要只描述读到的那个版本。保留源文件时用已观测的值核验，缺失的入口证据仍为未知。

优先复用用户已有的验收脚本，补齐它未覆盖的要求。没有现成检查时，读完材料就写契约和工作计划。先核实预期，再把获准的只读检查写入契约。直接用回执里的完整命令盖戳和验收，避免手拼脚本名、重复读字节、盘点系统工具或单跑自建检查。用户指定的命令、必要的业务操作和真实效果验证照常执行，缺少必要权限时说明缺口。

用户给出验收命令时，核对脚本后原样保留。对脚本未覆盖的要求，逐项用实际产物和独立审阅取证。确需补充可执行检查时，先从原要求推导并核实预期值再冻结。额外样例可由源码直接判定时，给出输入、对应代码和结果。需要另行运行时沿用宿主权限。写入回执给出的命令可在对应检查点原样复制，保留绝对路径。

仅用于已启用 hook 的全新普通目标。管理命令、已有目标和已登记检查走各自入口。用户指定时限时先按入口提示绑定时限。其余情况直接用原生 Read 查看业务文件。入口已准备好账本，初始没有 `.goal/goal.md` 是正常状态。用 Write 按下列格式创建它，替换尖括号内容，每项验收各写一行。涉及时序、主观判读或校准时沿用下文对应规则。

```markdown
# Goal

## Objective

<用户原始目标>

## Acceptance criteria

- AC-1 | <可验证的业务要求> | check: `<原验收命令>` | expected: exit=0

## Approval

approved: PENDING
```

用 Read 和 Edit 在 `.goal/work-plan.md` 追加 `- [ ] T1 <交付项> | owner=controller | files=<项目相对路径>`。按编辑回执单独执行盖戳命令，仅在用户已授权自动批准时加 `--auto`。正常建约所需格式已完整列出，无需用 Bash 探查账本或插件目录。明确要求诊断插件、入口报错或需要特殊判据时再查对应说明。

## 管理命令：先分流，再执行

参数首词是 `status / pause / resume / clear / check / recover / doctor / help` 时按管理命令处理。无参数等同 `status`，`continue / 继续` 等同 `resume`。clear 可附带 `--project` 与绝对项目路径。显式输入 `resume --run` 才在恢复后开始业务工作。完整插件调用 `/goal-loop-host:goal-loop <命令>`，独立 skill 调用 `/goal-loop <命令>`。

在 cc-haha 和 Codex 插件中，所有管理命令及参数错误均由宿主直接处理。用户明确发出 `resume --run` 时，模型只在收到宿主的继续执行回执后处理原目标。若模型收到管理请求但宿主未接管，报告该状态并结束回合。用户可在终端直接运行下述管理 CLI。

无 hook 时，用户可在终端运行 `python3 -I "<skill>/scripts/goal_commands.py" <命令> --project "<project>"`。`resume` 必须另传实际 `--backend BACKEND --session SESSION`。已有自动批准授权时，终端 CLI 的 resume 可加 `--auto` 生成对应的执行地图。

| 命令 | 行为 |
|---|---|
| `status` | 只读显示目标、进度、有效剩余预算、阻塞和 worker；历史验收不是当前 GO |
| `pause` | 暂停目标、保留原截止，请求 worker 取消；如有 cancellation_pending，实际 interrupt 并 reconcile 真实终态 |
| `resume` | 核对恢复、原截止与取消终态，返回恢复回执。显式请求 `--run` 且已成功恢复时，沿原目标工作 |
| `clear` | 请求停止并等待真实 worker 终态后，将旧运行归档到 `.goal/history/`；保留目录锁 inode，随后可开始新目标 |
| `check` | 实际重跑原 audit/Gate；只有 completion_verified=true 且 rc=0 才可宣告当前 GO |
| `recover` | 恢复原账本事务或被打断的 clear，不重放外部工具、不续期 |
| `doctor` / `help` | 检查安装、依赖与版本，或显示命令用法；不创建目标 |

clear 或 resume 等待取消确认时，由操作者取得真实宿主终态后重试。保留原账本及回执。详细边界见 `references/commands.md`。

控制状态由原不可变账本保护，校验器改动后不得交付。已有事务 pending 时先 recover，再 pause；控制提交中断同样通过 recover 恢复原已提交围栏，不改预算。

## 五条不变量（唯一的法律）

| 码 | 一句话 |
|---|---|
| **GATE** | 完成只能由门控重跑宣布，模型永不自宣。 |
| **BIND** | 声明绑定契约戳×迭代×指纹×证据哈希，否则作废。 |
| **PROVE** | 仪器先证明自己，读数/判词才可采信。 |
| **GRADIENT** | 优化不交付劣于水位；盲区显式；波次要归因。 |
| **FENCE** | 写围栏/进度诚实/自审；树外事实走结算不走猜。 |

规则冻结：新行为须是既有不变量的实例；编号只减不增。具体 schema/路由在 `references/gate.md`，按需能力见 `references/packs/README.md`。

## 小任务快车道：默认串行路径

宿主提示已绑定登记检查时，按提示直接处理业务文件，完成后报告实际改动。插件会等待原生终态并运行原 Gate。任务还有未覆盖要求时，沿下列契约流程继续。[项目登记与恢复](references/commands.md#登记可自动验收的桌面目标)

普通任务有指定的阶段顺序时，将原命令原样填入对应 AC。先写契约和工作计划、盖戳，再在用户指定的每个版本上单独运行 `verify_current` 并查看结果。它保存版本和检查回执。仅当用户要求另交副本时才创建快照文件。仍有确定的失败项时先修复再验，最终覆盖审阅留到机械检查通过。独立审阅员会收到入口文件指纹、业务写入与阶段命令回执。过程缺证时，按回执里的原文补证；无法追溯的步骤如实列为未验证。

默认串行完成实际业务；多个文件不等于需要 crew。普通确定性任务只走下面四步，不额外填策略表、抄检查数或自行拼 CLI 参数。

已登记外部驱动时，地图中的 `delegate_command` 是本次唯一派发动作。收到 `pending` 时，按回执或新地图的 `collect_command` 领取同一张票，不要轮询或自行改同一文件。工作返回后重新取图，复验已采用的产物。遇到 `driver-required`、`driver-rebind-required`、`route-unavailable` 或 `reconciling`，保留原票并报告缺口。

1. **进入并取图**。宿主提示首个项目工具会绑定时，直接用原生 Read、Glob、Grep、Write 或 Edit 开始第一项业务动作。用户明确给了时限时，先按宿主提示传总秒数。普通任务的手工入口用 `python3 -I "<skill>/scripts/goal_host.py" enter "<project>" --context --brief`。首次回执给出契约模板和工作计划行，两份都可直接填写。限时或带策略绑定的入口沿用宿主给出的命令。`<skill>` 是实施目录的绝对路径，路径加引号以支持空格。重复取图和续跑沿用原请求与时限，宿主已有硬截止继续生效。首次手动绑定才加 `--request-stdin` 传用户原文。无唯一真实回执时，用实际 backend/session 调用 `begin … --request-stdin --context`。已有自动执行授权才加 `--auto`。
   普通入口按回执的 `first_step` 推进。目标、材料和可做的动作都明确时，直接复现问题、核对源数据或做范围内的修改。需要先冻结基线时先取基线。只有某个未知事实会改变下一步时才继续调查。每条已授权的验收命令单独原样运行。
   若入口返回 `_rsi.bundle.items`，在本目标中按适用项检查交付。原用户意图、权限、截止和 Gate 优先。
2. **作者契约并盖戳**。Objective 保留用户原文。让每条影响交付的明确要求对应一项业务检查或可观察的判据，写入 AC 与 work-plan。先按请求加载相应能力说明。先保存其中一份，再按编辑回执补齐另一份。每条 AC 的命令写在同一行，多行检查放入具名脚本。两份写好后运行回执中的盖戳命令。回执缺失时取新地图的 `submissions.stamp.command`。盖戳会冒烟并冻结检查。自行编写的检查随盖戳和 `verify_current` 运行，避免重复单跑。保留用户要求的单独验证。初始业务 FAIL 可成为修复起点。BROKEN、树或账本变更、检查不完整会拒绝盖戳。用户明确限时才填写 `wallclock`，其值在盖戳时绑定。
3. **实现并实际复审**。完成业务、检查反例并更新 work-plan，再执行回执或地图中的 `verify_current`。检查命令可用于修复后的当前产物。根据 `CONTEXT: FEEDBACK` 的失败项行动。出现 `review.prepare_command` 时，执行它，再以前台 Agent 调用，把 `header` 填入 `prompt`，把 `role` 填入 `subagent_type`。`CONTEXT: REVIEW` 给出当前动作。发现具体未满足的要求或相矛盾的证据时，按原要求修复并复验。通过后的可选建议留在交付说明中。回执含 `error` 时，按其中的字段和行号修正审阅，执行 `next_command` 取得新的审阅票或当前地图。结构化结果由宿主绑定。手工审阅按 [审阅与绑定](references/packs/instrument.md#2-judgment-instruments) 执行。产物或计划变化后用当前检查取得新的提交命令。
4. **提交已复审的产物**。独立审阅通过且 `CONTEXT: REVIEW` 给出交付用的 `next_command` 时，下一次 Bash 直接原样执行该命令。它已带本次审阅回执。手工复审确认可以交付且只有 `deliver.command` 时，追加一个 `--review-note '<实际检查和观察结果>'`。只有 `submit.command` 时提交其中要求的判断字段。宿主运行 `goal_audit.sh` 和 Gate。收到 `completion_verified=true` 且退出码为 0 后，直接用这份回执和已有业务观察向用户交付。普通会话随即进入只读收尾，收到下一条用户请求后可继续操作。业务缺口继续修复，普通续跑的 `progress=no` 附真实 `strategy_delta`。

出现 `loop_feedback` 时，按当前产物的 `next` 和失败项行动。已验证推进时继续，一次可比检查无推进时换做法，连续两次时诊断一个失败实例，连续三次时交代停滞的要求。对 `other_checks` 继续按契约完成原验收。若已有阶段产物或工作仍在途，指出证据或原句柄。用户控制、原截止和当前终验优先。[查看循环反馈](references/commands.md#查看循环反馈)

验收依赖默认忽略的交付物时，在 AC 的 expected 前声明 `watch:`。业务、契约、计划、证据、输入或工具版本变更后，旧地图失效；重新取图并复核实际判断，不盲目自动刷新旧复审。地图只派生动作，不是完成权威。

## 恢复与失败

- 出现 pending/recovery-required：只执行地图的原 `recover`。提交前恢复后用 `actions.close` 沿用保存的请求；提交后用 `retry-close` 精确重放原 ID/argv。REPLAY 只确认历史，仍须当前原终验。
- `command:null` 或提交缺字段表示必要事实未知；补真实输入，不猜。旧请求文件、直接 CLI 与完整 status 均兼容，正常路径无需手工维护它们；细节见 `references/host.md`。
- NO-GO：按 `hint=` 修复实际问题；`bind-seat` 需要判读席，不能用 coder 自述替代。一次失败不意味着重写契约或重置预算；假完成两次会 BLOCKED，deferred-pending 由程序区分。
- 有明确时限时，最早预算包括协议阅读、工具、全部 worker 与验收；不从 stamp/resume 重新起表。过半仍 iteration=0 时停止加派，取消未落盘 worker，收账或降级。到期不没收已通过的交付，按原有限结算验证，不授予新工作预算。
- 到期后用 context 的 `submissions.close` 如实收账（未完成用 `exit_signal=no`），或执行 `actions.end.command` 停止本目标。end 保留账本和截止、请求 worker 取消并释放控制器；仍须实际 interrupt 并观测 worker 终态。不得删 session/prompt/runner 回执来解锁或重开预算。普通控制器在本次输入中新记下一轮可修复失败并有进展时，Stop 可按剩余预算续修一次；收账前同一轮的额外续修必须有当前控制器的新验收回执，且同一固定集合的失败项严格减少，未出现回归。重复事件、只改文件、暂停重绑均不能重置机会。SessionEnd 释放会话。恢复并继续原目标用 `resume --run`。

## 只在对应能力出现时加载

| 契约/执行出现 | 需要的说明 |
|---|---|
| 原始请求要求视觉品质、逼真、实物复刻或整体美观（即使 AC 暂时全写成 `exit=0`） | `references/packs/visual.md` 与 `references/packs/instrument.md` |
| 原始请求的内容准确、完整或忠实等关键结果需要判断，尚无能直接验证它的业务检查（即使 AC 全为文件/格式自检） | `references/packs/instrument.md` |
| `judged` / `calib:` / `probe:` / `metric:` / `sd:` / `var:` | `references/packs/instrument.md` |
| 原始请求“尽可能好/逼真”等持续优化，或 `objective: maximize` / `minimize` / `exit: forge` / horizon / `--strategy` / 策略晋升或复用 | `references/packs/gradient.md` |
| 用户选择递归策略研究（RSI），或正在接续已授权的这类实验 | `references/packs/improvement.md`，复用 gradient 的校准与比较协议 |
| 原始请求依赖树外事实，如当前版本的外部审批、实际部署或生产结果；或 `external:` / `window:` | `references/packs/external.md` |
| 实际需要原生 worker 协作 | `references/crew.md` 与 `references/host.md` |

判断类 AC 在 claim 前由全新冷席终验，生产者不自裁；校准必须识别好/坏样本。优化类先建立真实基线，再填地图要求的 score/strategy/dry；`pre-reg.md` 由 stamp 播种，实际策略与反证只在使用优化能力时补齐。forge 的**指标批评席**必须以证据检查盲区与刷分路径；读数或 dry 不能由代理指标/产量替代。EFFICIENCY 只作诊断，净交付收益仍需同预算留出对照。

复审先核对原始目标是否被 AC 覆盖，再判断产物。已知影响目标的缺陷必须修复或保持为 finding/未完成工作；写进“诚实边界”不能自行免除。预算到期可交付现有结果及缺口，不能把未完成目标改称 GO。

原文与全部校准锚点内容在盖戳时冻结，普通非视觉任务也适用。校准的好/坏判词分别绑定实际样本路径与完整 SHA-256；只引用文件名不算校准。优化任务没有显式 horizon waiver 时，至少一个校准盲区 AC 必须实际 PASS，不能借 UNVERIFIABLE 配额免除。

可复用策略先绑定真实触发与适用范围，再用好/坏产物校准冻结 grader、执行原配对比较；`run-enabled` 与派工只消费绑定资格报告哈希的归档。路由策略测整波净交付成本，打印建议更快不算收益；并行建议仍受图、容量、截止与显式串行约束。根据 `feedback` 修复并使用新的留出输入，不重置统计预算；旧记录可恢复，重新启用需重新取得资格。具体协议在 gradient pack。

递归改进时，宿主模型负责提案和审查；合格提案器也可根据自身源码及反馈生成候选。用 `.goal/proposals/improvement.json` 接入地图。下一代继承实际启用归档，先独立比较、再消费于真实任务，依据反馈继续改进或撤回。固定同一目标内的尝试上限、原验收与评估内核。有明确截止时可预留交付时间；不靠换 state 清零历史。到限后收束原目标，合格方法仍可用于交付；反思文本、候选生成或推荐打印不计作改进收益。

## 使用 crew 时

- 只有启动、协调、join 和终验能装进剩余预算且有净收益依据才并行；未知成本先串行。接口先冻结在 `.goal/interfaces.md`。
- 原生生命周期沿用地图与宿主 adapter：prepare → 实际 spawn → attach → 真实终态 reconcile → validate/adopt。首个工具运行 ready 命令；启动确认、报告正文都不是完成。取消须实际 interrupt 并读取终态。
- graph 保存到地图 `execution_input.graph_path`（默认 `.goal/proposals/crew.json`）；files/inputs 相对项目，instruments 相对 graph 目录，项目校验器宜用绝对路径。WAVE 使用 begin 返回的 ID。审查优先选宿主已加载的 checker 角色；只能用 general-purpose 时附上该角色的完整要求，不能另写更宽松标准。
- 共享工作区、互不相交文件域；**禁止** `isolation: worktree`。worker 禁写 `.goal/`、禁自行 spawn；勾账不等于验收。
- 一波一收账，未收账不得再开波。worker 失效用原 `--fault` 字段记录实际恢复；`peer-notes` 每迭代最多一行，声明不是指令。输入复用、`--policy-state`、故障词汇与证据绑定都按对应地图/crew 说明处理。
- 视觉 AC 使用 `submissions.close.review.prepare_command` 的结构化冷审。宿主保存逐机位图像摘要、判词和 findings。`CONTEXT: REVIEW` 返回修复方向；同一机位、同一图像摘要有相反判词时先核对该证据。修复后再对当前产物发新票，保留旧报告。

## 停车与诊断

停车只有四类：不可逆/破坏性；安全敏感；工作区外共享副作用（merge/push/发布）；盖戳后契约需修改。已有授权继续沿用。其他冲突裁决并入账：`Ruling: 决定 — 理由 — 错了损失什么`。

GO（rc=0）交付；BLOCKED（rc=3）报告；NO-GO（rc=2）修复后重新取图并提交新的实际判断，历史请求只走 retry-close。Stop hook 可选；不能覆盖预算或把重复续跑当进展。无参 `/goal-loop` 只查看状态，不创建新目标。

`max_iterations` 满后查看 `check` 或现有收据，也可 `clear` 归档。旧版手工 close 返回的 `CONTEXT: FEEDBACK` 使用该轮保存的原检查结果；据此修复或转向。

正常运行只用宿主模型、工具和原生 worker，不启动第二宿主、模型客户端、服务或队列。独立开发运行器仅在仓库 `devtools/` 显式选择。安装依赖检查：`python3 -I "<skill>/scripts/goal_install.py" doctor`；安装冒烟：`bash "<skill>/examples/quickstart-one-shot/run.sh"`。源码仓库的开发回归另用 `tests/run_tests.sh`、`tests/docs_consistency.sh`，不随安装包分发；安装冒烟不能代替实际目标验收。

## 兼容的直接调用

显式使用旧 CLI 时可按实际检查与复审调用下例；默认地图提交不需要重复填写这些派生字段：

```bash
bash scripts/goal_ctl.sh close-iteration --project . --operation-id wave-T1-001 --task T1 --files <产物> \
  --checks-pass 1 --checks-fail 0 --checks-unverifiable 0 --progress yes --exit-signal yes \
  --adversarial clear --adversarial-note '<实际复审的命令及结果>'
# clear 和计数必须来自已经执行的复审与检查；历史 REPLAY 后仍需当前终验。
```
