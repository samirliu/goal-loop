# Goal Loop

[English](README.md) · **简体中文**

**v4.7.13** 帮助 cc-haha、Claude Code 和 Codex 把一条目标执行到可核验的交付。用户给出交付物和验收条件，宿主模型负责做事，插件保存原请求、决定绑定的事实、实际动作与检查证据，并保留最终交付版本。任务中断后可以从原账本恢复。

**4.7.13 更新** · P1-1 加固方法与判断型交付的批准前校准。验收项命名的 `.goal/checks` 脚本必须在盖戳前存在。草稿检查器若因自身代码错误（例如无效正则表达式）退出，会被报告为 `BROKEN`；自编检查器出现红基线时会保持 `PENDING`，直到完成校准并用 `initial: fail` 明确声明预期起始失败。T27 交接夹具会拒绝无依据的条件与推断。详见[单目标控制器改造验收](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/agentic-loop-next-acceptance.md)。

在 4.7.12 验收记录中，两笔 cc-haha 任务（一笔普通、一笔登记）通过原 Gate 和独立验收，零额外接手。第三笔普通交接任务产物合格，但停在一次读取项目外插件文件的未回答权限请求，保留为负例。真实 Codex CLI 的原生 Hook、审阅子代理与原 Gate 已用离线脚本模型跑通；真实 `gpt-6.3-astra` 原生 Hook 复跑仍待额度恢复。隔离自我优化只到达 E0/E1，没有真实自动采用。[各构建的验证范围](docs/history.md)

在源码仓库运行 `python3 -B devtools/evaluate_delivery.py loop-history 项目目录` 可按宿主和构建查看本地执行记录。[取证与适用边界](references/host.md#目标执行观察)

cc-haha 和 Codex 的管理命令由宿主直接执行。`resume` 恢复原目标状态，`resume --run` 恢复后继续业务工作。登记桌面目标的 `clear` 可在当前会话完成归档，保留旧账本和业务文件。详见[管理命令](references/commands.md)。

## 目标怎样执行

[![Goal Loop 4.7.13 执行架构，包含统一控制器、验收校准、独立审阅、目标内方法试用、原 Gate 与离线试验。](docs/architecture/goal-loop-preview.png)](docs/architecture/goal-loop.html)

下载或克隆仓库后，用浏览器打开 **`docs/architecture/goal-loop.html`**。点击节点查看职责和对应源码。右上角是离线评估分支，启动隔离试验需要另行授权。[交互图文件](docs/architecture/goal-loop.html) · [目标模板](docs/objective-template.md)

| 环节 | 在一笔目标里实际做什么 |
| --- | --- |
| **Loop** | 统一控制器按当前未过的验收项、产物版本、检查和回执选一个动作。普通目标在 cc-haha、Claude Code 或 Codex 中启动；预先登记可写文件和检查的桌面目标由 cc-haha 绑定原授权与原生会话。宿主与工作者只投影这一决定，不再另选业务动作。 |
| **Evals** | 对当前产物执行原检查，并把结果绑定到产生它的决定和版本。需要独立判读时，审阅者按原请求检查具名原件和证据。仍有效的缺陷或缺证继续阻止交付。 |
| **Metrics** | 用同一组用例比较失败项和已过项，同时分开保存决定的依据、实际动作与结果。持续修好允许继续，原样重复失败会提示换路，已过项退化会触发复验。 |
| **Evolve** | 只为控制器选定的验收项和工作单元提出方法。用真实工具动作和后继原检查判断采用、复用或撤回；发生退化时恢复已验证方法并复验受影响内容。一次性任务可以直接交付。 |

**交付由原 Gate 裁决。** 普通目标核对原 audit 和 Gate 回执。登记桌面目标还须核对原生终态；原会话失败且交付仍开放时，`status` 会提示 `needs-resume`。方向审阅、方法收益和离线评分均不能替代原 Gate。离线评分用于复盘质量、额外接手和收尾时间。

4.7.5 使用 MiniMax-M3.1-Flash 在 cc-haha 实测七笔任务。五笔登记目标通过原 Gate 和独立业务验收，均无需额外接手。两笔普通目标遇到额外授权请求，未完成交付。三类登记任务验证了目标内方法的首次采用和后续复用。Codex 发布包通过定向回归，线上整单证据来自开发构建。[构建与逐笔结果](https://github.com/samirliu/goal-loop/blob/main/docs/evidence/cross-business-close.md)

## 安装

推荐完整插件，适用于 Claude Code 和提供相同插件接口的 cc-haha。下文用 `claude-haha`；如果你的别名叫 `cc-haha`，替换命令名即可。官方 Claude Code 使用 `claude`。

在源码仓库检查依赖并生成一个新的固定安装目录：

```bash
python3 scripts/goal_install.py doctor
python3 scripts/goal_install.py plugin --output /ABS/goal-loop-package
claude-haha plugin validate /ABS/goal-loop-package/.claude-plugin/plugin.json
claude-haha plugin validate /ABS/goal-loop-package/.claude-plugin/marketplace.json
```

当前会话使用：

```bash
claude-haha --plugin-dir /ABS/goal-loop-package
# 会话中调用 /goal-loop-host:goal-loop <目标>
```

持久安装：

```bash
claude-haha plugin marketplace add /ABS/goal-loop-package
claude-haha plugin install goal-loop-host@goal-loop
```

本机 cc-haha 启动时会直接读取本地 marketplace，安装包目录需要保留。开发时可用 `--plugin-dir /ABS/goal-loop` 加载工作树；持久安装使用构建目录，避免把未跟踪的本地文件一起缓存。构建目录必须不存在，更新时生成新目录并重新注册/加载，不能覆盖正在使用的包。

插件固定提供 `/goal-loop-host:goal-loop`、`/goal-loop-host:contract-forge`、5 个带 `goal-loop-host:` 前缀的角色及 8 类 hooks。实施资源由 `${CLAUDE_PLUGIN_ROOT}` 绑定，版本缓存目录名不会改变调用名。根 SKILL.md 是正文来源，`skills/goal-loop/SKILL.md` 是生成入口；修改根正文后执行 `python3 scripts/goal_install.py sync-entry`。版本更新后开启新会话。

只安装独立 skill：

```bash
python3 scripts/goal_install.py skill --config-dir ~/.claude --with-companion
# 会话中调用 /goal-loop <目标>，或 Skill 工具的 goal-loop
```

这会复制全部运行资源，并注册 5 个全局角色。companion 可选；不会改写 settings.json 或覆盖同名 skill/角色，`skills/`、`agents/` 必须是配置目录内的真实目录。已有安装请使用新的配置目录验证，或先备份并移走旧安装。

| 安装模式 | skill / 角色 | 宿主事件 |
| --- | --- | --- |
| 完整插件（推荐） | 2 个命名空间 skill、5 个角色 | 自动加载 8 类 hooks |
| 独立 skill | goal-loop、5 个全局角色；companion 可选 | 显式 host bridge，不自动安装 hooks |

本机 cc-haha 源码版 `999.0.0-local` 的默认文件搜索会静默漏载全局 agent；独立 skill 安装后使用下面的选项核对并启动。完整插件和已验证的官方 Claude Code 2.1.83 无需该选项。

```bash
CLAUDE_CODE_USE_NATIVE_FILE_SEARCH=1 claude-haha agents
CLAUDE_CODE_USE_NATIVE_FILE_SEARCH=1 claude-haha
```

依赖：POSIX Python 3.10+、Bash 3.2+、GNU awk 和常见 UNIX 工具；SHA-256 需 `sha256sum`、`shasum` 或 `openssl` 之一。macOS 系统 Bash 可用，需另备 gawk（例如 `brew install gawk`）；Linux 可安装 `gawk`。无 jq、无 GNU timeout 硬依赖。Doctor 只检查依赖，不自动安装软件。

默认包由 [运行清单](assets/install-files.json) 构建，仅携带运行资源、当前说明、离线架构图和可运行示例；开发评测资料、历史案例和归档单独保留。历史证据可通过 `goal_install.py history --output /ABS/history` 导出，或给 plugin/skill 安装加 `--with-history` 构建完整包；见[历史证据与分发](docs/history.md)。构建器按清单复制文件，包含 [MIT 许可证](LICENSE)。原生 Windows Python 的锁/进程组能力未覆盖。

### 在本地 Codex 中使用

从本仓库构建 Codex 专用安装包。下面的命令生成一个新目录，注册本地 marketplace 并安装插件。请保留这个目录。

```sh
package="$HOME/.local/share/goal-loop/codex/$(date +%Y%m%d-%H%M%S)"
python3 -I adapters/codex/build.py --output "$package"
codex plugin marketplace add "$package"
codex plugin add goal-loop@goal-loop-local
```

在 Codex 输入 `/hooks`，审阅并信任来源为 `goal-loop@goal-loop-local` 的命令。桌面端也可从设置里的 Hooks 完成审阅。打开业务项目的新会话，输入：

```text
$goal-loop help
$goal-loop 修复订单导出的日期排序。相同日期保留原顺序。验收用现有导出样本和回归测试，允许自动批准这份验收契约并调用独立审阅者。
```

普通目标从原生用户回执进入同一套契约、执行地图、失败续修、局部方法试用和最终 Gate。独立审阅依赖宿主开放原生子代理，插件按票据关联派发、就绪与真实终态。当前版本缺审或检查失败时，交付保持待验收。登记桌面目标继续使用 cc-haha 的授权和结算入口。同一项目的一次运行由发起它的宿主控制；要换宿主，先在原宿主中归档该目标。

| Codex 中的输入 | 用途 |
| --- | --- |
| `$goal-loop status`、`$goal-loop check` | 查看状态、运行原终验 |
| `$goal-loop pause`、`$goal-loop resume` | 暂停或按原预算恢复 |
| `$goal-loop resume --run` | 先由宿主恢复，再显式启动原目标的业务工作 |
| `$goal-loop clear` | 用脚本归档当前目标，保留历史 |
| `$goal-loop recover`、`$goal-loop doctor` | 恢复中断的账本事务、检查运行依赖 |

管理命令由宿主 hook 执行并直接返回回执。单独输入 `resume` 只恢复运行状态。需要模型继续业务时，显式输入 `resume --run`。已有其他同名 skill 时可用 `$goal-loop:goal-loop`。更新构建后按 Codex 提示重新审阅 hooks。[宿主接入细节](references/host.md#原生配置) · [Codex 官方 hooks 说明](https://learn.chatgpt.com/docs/hooks)

## 使用与完成判定

插件入口支持以下管理子命令，无参数等同 `status`：

```text
/goal-loop-host:goal-loop status
/goal-loop-host:goal-loop pause
/goal-loop-host:goal-loop resume
/goal-loop-host:goal-loop resume --run
/goal-loop-host:goal-loop clear
/goal-loop-host:goal-loop check
/goal-loop-host:goal-loop recover
/goal-loop-host:goal-loop doctor
```

`help` 显示用法，`continue` / `继续` 是 resume 的兼容别名。独立 skill 使用 `/goal-loop <命令>`。
暂停和恢复沿用原截止；clear 将旧运行完整归档到 `.goal/history/`，待真实 worker 终态确认后才清除当前目标。
check 实际执行原 audit/Gate，recover 不重放外部工具。管理调用不会被保存为新目标；
详细行为与无 hook 的调用方式见[管理命令](references/commands.md)。

暂停/恢复的控制状态进入同一不可变账本。验收脚本改动控制状态会被拒绝；
提交中断时，recover 恢复已提交的控制状态和原预算。已有账本事务 pending 时先 recover，再 pause。

在会话中给出目标即可，默认不限总时长。有明确时限时可在目标中写出。先保留原始请求，逐项写能失败的 AC；批准后冻结契约。已有自动批准授权才使用 `--auto`。预算从最早可观察入口计算，stamp、resume 和重试不会续期。

```text
原始请求 → 契约与批准 → 实现 / 必要的 crew → 实际检查与冷席复审
        → 收账 → audit + Gate → GO 交付 / NO-GO 继续 / BLOCKED 停车
```

普通 Claude Code 和 cc-haha 会话可用第一个项目文件工具绑定目标。材料齐备后先复现问题、核对源数据或做范围内的修改。新目标从自己的默认方法开始。固定用例或独立审阅暴露重复的来源查找时，插件可在当前验收项内建议局部试用。账本分别记录建议、原生读写、原检查和后继复用。填写验收契约和工作计划时，工具回执会给出缺项或下一条盖戳命令。`submissions.stamp` 合并冒烟与盖戳。[普通任务的四步流程](SKILL.md#小任务快车道默认串行路径)

实际检查和独立审阅齐备时，宿主返回当前版本的交付命令。执行后凭原 audit 和 Gate 回执向用户报告。普通 Claude 会话通过此路径完成终验后进入只读收尾，下一条用户请求可恢复写入。计划仍有待办、检查失败或产物版本变化时，按当前地图修复并复验。[普通入口的审阅与交付](references/commands.md#普通入口的审阅与交付)

cc-haha 已登记任务的验收和可写文件由原授权绑定。原请求包含需要独立核实的过程时，审阅员可以引用绑定本次产物版本的过程记录，逐项核对实际写入、检查顺序与结果。全检通过、没有未决工作且仍需独立审阅时，工具回执会给出派审命令。审阅和在途工作都结清后，工具回执会提示结束回复。宿主观察原生终态，再运行原 Gate 并结算。[登记桌面目标与恢复](references/commands.md#登记可自动验收的桌面目标)

独立入口使用安装根的绝对路径，包含空格时引用完整路径：

```bash
python3 -I "/ABS/goal-loop-package/scripts/goal_host.py" enter /ABS/project --context --brief
```

`enter` 从唯一真实宿主回执取会话身份。用户明确限时时，在项目路径之后传总秒数。没有 hook 时用显式 bridge 传入实际 backend、session 和原始请求。[宿主适配](references/host.md)

| 返回码 | 结果 | 后续动作 |
| --- | --- | --- |
| 0 | GO | 当前终验通过后交付 |
| 2 | NO-GO | 修复缺陷后继续 |
| 3 | BLOCKED | 按预算/熔断/阻塞原因停车并报告 |
| 4 | 状态或调用错误 | 按错误修复、恢复或重取地图 |

判断类证据绑定当前迭代、内容指纹和实际 artifact；地板检查由 Gate 重新执行。视觉任务还须校准冷席、读取实际参考及承诺机位的截图，未解决缺陷不能用 `clear` 放行。优化任务的 `exit: forge` 要求质量地板、实际探测覆盖和连续 dry 资格；外部审批/部署等事实须实际结算。

| 需要的能力 | 维护中的说明 |
| --- | --- |
| 检查顺序、错误与不变量 | [Gate](references/gate.md) |
| 内容判读、校准与仪器 | [Instrument](references/packs/instrument.md) |
| 视觉逼真度、参考和冷席证据 | [Visual](references/packs/visual.md) |
| 优化、forge、策略晋升与撤回 | [Gradient](references/packs/gradient.md) |
| 有界递归改进、提案器、多代消费与回退 | [Improvement](references/packs/improvement.md) |
| 外部事实与延迟结算 | [External](references/packs/external.md) |
| crew 文件域、检查及真实生命周期 | [Crew](references/crew.md) / [Host](references/host.md) |
| 锁、幂等、中断与恢复 | [事务状态](docs/transaction-state.md) |

出现 `recovery-required` 时，先执行返回的恢复命令：

```bash
bash scripts/goal_ctl.sh recover --project /ABS/project
```

恢复不重放外部工具、不重置预算。旧账本若明确要求迁移，再用 `goal_ctl.sh migrate`；不能借迁移接受与历史冲突的手改内容。

## 开发版的可选执行方式

普通目标无需配置监督器或路由。各视图与执行入口只投影同一个控制器决定，不能另选业务动作；该决定绑定原义务与观测结果。外部工作未结束时沿用原票据，旧命令不能重复派发。工作返回后仍要按原合约检查当前文件。目标内试过的方法只有遇到后续同类决策和工作单元才有复用机会。更深的改进必须经过父版的真实复用；发生退化时会撤回后代、恢复最近有效的父版并复验受影响内容。命名的内部检查器必须在批准前存在并完成校准。

持续处理已授权的新批次时，可以使用[开发驱动器](https://github.com/samirliu/goal-loop/tree/main/devtools/autonomy)。每批单独记账，没有新输入时保持等待。要按节点选择不同模型，先登记受信路由，再显式接入前台驱动器。工作回执分别记录选定模型、实际报告的模型和产物贡献。原 Gate 保留交付裁决权。开发试验不会自动替换日常插件。

[普通目标试验指南](https://github.com/samirliu/goal-loop/tree/main/devtools/autonomy#measure-one-ordinary-efficiency-change)说明如何从真实决策中定位重复损失，在隔离环境中一次只验证一项改动。主指标为每份合格交付的耗时，同时核对独验结果与接手次数。缺失回执或请求授权时暂停后续派发。

## 验证与开发

安装冒烟无需模型 API，也不能替代实际目标验收：

```bash
python3 /ABS/goal-loop-package/scripts/goal_install.py doctor
bash /ABS/goal-loop-package/examples/quickstart-one-shot/run.sh
```

源码仓库的检查与 CI 一致：

```bash
bash tests/run_tests.sh
bash tests/test_parse.sh
bash tests/docs_consistency.sh
bash companions/contract-forge/tests/run_fixtures.sh
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
```

用本地 cc-haha 源码复跑安装/加载检查，输出到不存在的仓库外目录：

```bash
python3 devtools/check_claude_install.py --harness-root /ABS/claude-code-haha --output /TMP/fresh-install-check
```

该检查使用隔离配置、管理 CLI、实际加载器、安装示例与合成 hook 回放，不调用模型 API。回放不能证明真实推理会话中的自动事件投递。

从源码仓库运行 `python3 -B devtools/evaluate_delivery.py loop-score --plugin /ABS/goal-loop-package`，按实际安装构建读取交付窗口。评分包括独立合格交付、零接手交付、虚报、成本和缺测。真实任务及回放各自按对应构建留档。[评分方法与历史记录](docs/history.md)

正常 skill/plugin 不启动另一个宿主。需要显式外部开发评测时使用源码中的 `devtools/goal_loop.sh`；旧 `scripts/goal_loop.sh` 仅返回迁移提示和 rc=4。`--dry-run` 可无 API 演练，实际模型调用需要相应任务授权。

当前说明、可运行示例与历史评估入口见 [文档索引](docs/README.md)；历史计划和冻结实验不代表当前工作树已验证。

## 已知边界

门控能验证声明和证据是否一致，需求覆盖仍依赖可靠复审；共享用户权限也不构成 OS 沙箱。预算和取消只覆盖已观察的本机入口与所属进程组，不证明服务端计算已取消。未采集的 tokens/费用保持 unknown。
