# 轻量审核流程（2026-11-01 起）

用户于 2026-11-01 授权把全量审核从 release-20261013 的审计级流程改为轻量流程（方案 B）。
本文件是轻量流程的设计与操作说明；与旧流程冲突时，在轻量审核范围内以本文件为准。

## 保留什么

- **逐条对照源码核机制**：核心与引擎以 manifest 固定 commit
  `624a67329fe2ad440c5b344785a9c73fcf22ae63` 为准；三个官方 DLC 以本地公开检出为准并标注来源未固定。
- **A/B 独立双审**：A＝Gemini 4 Neon / Carbon（默认 `antigravity/gemini-4-neon`，备选 `antigravity/gemini-4-carbon`，thinking `high`，mode `full-access`；2026-11-26 因 Claude 订阅到期替换原 Opus 5.5），B＝GPT 6.1 Sol（`codex/gpt-6.1-sol`，thinking `medium`，mode `auto-review`）。
  每批的全部条目同时派给 A 和 B（不再区分免 B 项，也就不需要补派 B）。
- **宿主独立裁决**：模型结论不是事实；`confirmed` 才进修复，名称题交 Gemini 4 Argon 讨论。
- **运行时键同步**：同一 (source, tag) 的所有出现必须同改。
- **门禁与严格校验**：修复目标先过 `tools/i18n proposal --strict`（`lite_review.py strict`）；
  有改动的提交跑 `tools/lite_gates.py`（2026-11-01 用户同意精简）。只改译文数据（根目录 `*.lua`、
  `terminology/*.tsv`、`evidence/lite-review/`）且 `tools/`、`tests/`、`i18n/` 与上次完整 PASS 相同时，
  只跑验证矩阵「有界译文修改」要求的检查：doctor、strict lint、语义声明登记、运行键扫描与分类、
  三项术语审计、空白检查、严格核心构建（实测约 5 s）。改动触及其他路径、工具树变化、距上次完整 PASS
  满 10 批或显式 `--full` 时，跑完整 `tools/ci-gates.sh`（含工具单测，实测约 170 s），通过后记入
  `evidence/lite-review/full-gates.json`。DLC 组件当前无法单独构建（缺固定官方基线），DLC 译文改动由
  strict lint 覆盖加载与格式；引擎组件不进 addon，同样由 lint 覆盖。

## 去掉什么

- full_review 的 successor 逐轮链、历史轮核对与投影重放（每阶段约 20 分钟）。
- 每条 lane 的 harvest／归档意向／归档确认／读取审计／自有门禁。
- 因格式细节（JSON 前导语等）整条作废重派：宿主取出结果中的 JSON 值即可，内容不完整才重派。
- SPEC／PLAN／SCOPE／STATE 等任务文件与 DONE_VERIFIED 闭合谓词。

## 账本与维护期三档审核架构（2026-11-21 收敛版）

- **状态层（基线快照 + 增量处置账本）**：
  - `evidence/lite-review/state-snapshot.json`（schema v2）：由 `python3 -B tools/lite_review.py compact` 生成，仅保留在世单元及其各 lane（`A`/`B`/`M`）的最新 revision，取代原 `seed-R296.json`（完整历史归档于标签 `archive/evidence-pre-cleanup-20261120`）。`compact` 落盘后自动重载并断言各 lane 与待审集合 100% 等价。
  - `evidence/lite-review/ledger.jsonl`：记录自上次 `compact` 起的增量处置（每行含 `unit_id`、`revision_key`、`lanes`、`host`）。发版验收后可执行 `compact` 前移快照并清空增量账本。
  - **独立 `M` lane（维护者认证）**：纯术语/专名回调通过 `lite_review.py attest BATCH (--units FILE | --all-pending) [--exclude FILE] --reason STR` 记入 `M` lane。`M` 单元从 `pending_A` 移出，但**绝不计入 `reviewed_A`/`reviewed_B`**，`status` 单独报告 `attested_M` 与 `pending_AB_incl_M`。
  - **去噪规则**：
    - `lite_review.py record` 在所有预期 lane 100% 覆盖 `input.json` 且 0 ISSUE 时允许不写空 `decision.json`；一旦存在任何 ISSUE 且无 `decision.json` 则强失败。
    - `lite_gates.py` 仅在 `mode == "full"` 且 `passed == True` 时写入 `evidence/lite-review/batches/NNNN/gates.json`（供 `--mark` 锚定 `full-gates.json`）；子集门禁与失败诊断写入 `.artifacts/i18n/lite-review/batches/NNNN/gates.json`。
    - 过程日志（`input.json`、`prompt-*.txt`、`*.raw.txt`、`A.json`/`B.json`、`strict-result.json`）一律写入 `.artifacts/i18n/lite-review/batches/NNNN/`。
- **T1（快速通道 + 红线阻断门禁）**：
  - 适用：明确错字及维护者已授权、语境吻合的专名/术语回调（纯措辞改动按内容进入 T2，不整批豁免）。
  - 机器阻断：`terminology/*.tsv` 统一为 9 列（新增可选 `reject` 列，竖线分隔禁用译名），`lint_terminology` 校验列宽与自相矛盾；`tools/audit_dynamic.py` 新增 **S2.4 红线阻断检查**（`nil`/空 tag 跨全 tag 词边界匹配、`_t`/`tformat` 同 tag 词边界匹配、其余特定命名 tag 精确 source+tag 匹配），命中即写 stderr 并以退出码 `1` 阻断门禁。
- **T2（变更盲审）**：
  - `lite_review.py prepare BATCH --from-diff REVSPEC [--lane {A,B}]` 仅用 `git diff` 选条，**绝不向审核员暴露旧译或修改背景**；默认开启 `--expand-runtime-keys`，自动拉齐跨组件同 `(source, source_tag)` 运行时键。
  - 单审/双审按内容性质分档：纯措辞润色可单路（`--lane A`）；凡涉及数值、对象、方向或触发条件，即使只有两字也走双路（A+B）并核对源码。
- **T3（周期性分层盲审抽检）**：
  - `lite_review.py sample-t3 TAG --since COMMIT --seed INT [--changed N] [--unchanged M]` 对「Stratum 1（本期去重变更，强制包含 `M` 认证条目）」与「Stratum 2（全库未改存量）」分别抽样、分报结果。
  - 审核员仅读取统一 `terminology/` 与源码，输入包**不附逐条 `preferred` 提示**、不暴露旧译或 `M` 标记；原料写 `.artifacts/i18n/sample-quality/<TAG>/`，精简报告落盘 `evidence/quality/sample-<TAG>.md`。
- 单元以 (component, section, source, source_tag) 标识；revision 另含 target、args_order、special。
  译文改动后 revision 变化，该单元自动回到待审，下一批重审。

## 每批步骤

1. 选批：按文件顺序取下一组未审单元，至多 80 条，小文件可合并。
2. 生成输入：每条附 section、源文、译文、tag 及源码位置提示，由工具自动定位。
3. 并行派 A、B（Paseo），完成后从各 lane 写出的结果文件收取 JSON；最终回复只是一行摘要（2026-11-01 用户要求，减少宿主上下文）。
   2026-11-01 曾在每批派发前等待 3 分钟以放慢 Claude 额度消耗；2026-11-02 用户确认额度正常后取消（`LITE_DISPATCH_GAP` 默认 0 秒，需要时可再设为 180）。
4. 宿主逐条核对 ISSUE 的源码证据，写裁决；确认项直接修改译文，并同步同键条目。
5. 有译文改动时跑 strict proposal 与 `tools/lite_gates.py`；然后一次 git 提交（账本＋译文）。
6. 改过的单元在下一批自动重审。

## B 补审（2026-11-02 至 11-03，已完成）

旧流程中免 B 的 4,450 个名称类单元原先只有 A 结论。用户 2026-11-02 要求补做 B 审：
`lite_review.py prepare BATCH --lane B` 只选 A 已在当前 revision 审过、B 未审的单元，输入记 `"lanes": ["B"]`，
只派 B；`record` 按输入的 lanes 记账。裁决、修复与提交与普通批次相同，改过的单元回到 A／B 双审队列。
第 0255–0312 批完成补审；`status` 的 `pending_B_backfill` 归零后不再需要 `--lane B`。

## 宿主裁决的现行补充规则

- **英文与实现不符**（用户 2026-11-02；2026-11-19 补充精简原则）：优先回归英文原意，**只保留真正影响玩法决策的机制纠偏**，
  不把 Lua 实现分支或公式细节膨胀写回技能说明。确需按源码实际效果纠偏时，证据写源码行并注明 upstream text differs；
  占位符必须保留，错误在传给占位符的数值本身时（如显示值与实际伤害不同）译文无法纠正，记 advisory。
- **自拟名称**（物品、神器、技能、效果名等）：按常驻规则交 Gemini 4 Argon（`pi/opencode-go/gemini-4-argon`，
  thinking high，经 `mcpcall.py create_agent`；antigravity 通道曾 OOM，勿用）。连续批次中不逐条停下：
  当批记 advisory 并入队（`tools/lite_queue_names.sh`），攒够一轮后交 Gemini，宿主做双向撞名检查，
  再开维护批执行。与库内既有译名、术语表 preferred 不一致的客观错误当批直接改。
- **维护批**：不经 A/B 的成批改动（命名轮、按实现改写、用户裁决）写
  `batches/NNNN/maintenance.json`（授权、改动清单、未改项与理由），随后由 `lite_close.sh` 提交；
  改过的单元下一批自动进入 A/B 复审。
- 运行时键 (source, tag) 在所有组件文件（含 `engine.lua`、`mod-boot.lua`）同改；修复对照整句；
  改写前比对英文原文的换行数。
- **盲审**（用户 2026-11-04）：审核员（含专项复查、测试复核）的提示与输入不得透露条目的修改原因、改写背景、
  已知问题、上一轮意见或预期结论；示例只用自拟句，不取自本批。`lite_review.py prepare` 不再写 `previously_reviewed`。
- **改写后通读**（用户 2026-11-04）：改写者（宿主或修复子代理）改完把占位符代入示例值（`%d`→12、`%s`→实际会出现的词），
  通读整句检查语序、病句和断开的空格；整句重写，不在旧句子里局部插入限定成分。
  缘起：0241 纹身说明插入「每类各」成「对 %s 效果每类各解除你随机一个」，0242 A/B 均判 OK，实机测试才发现。

## 驱动脚本（2026-11-03 收入 `tools/`）

| 脚本 | 作用 |
|---|---|
| `tools/lite_dispatch.sh BATCH` | 派 A、B（`LITE_LANE=B` 只派 B），等待、收取、归档 |
| `tools/lite_close.sh BATCH NEXT "subject" "body"` | 门禁（有译文或工具改动时）、提交、标记完整门禁、经 `tools/push_github.sh` 推送；NEXT 非空时 prepare 并派发 |
| `tools/lite_loop.sh START [N]` | 无 ISSUE 的批自动记账、提交、派下一批；有 ISSUE 时以退出码 2（NEEDS-ADJUDICATION）停下 |
| `tools/lite_queue_names.sh BATCH` | B 补审批的 ISSUE 全是自拟名时：入队、记 advisory、收口并继续循环 |

`lite_dispatch.sh` 通过 Paseo CLI 派发，已验证 CLI 0.17.4。它使用当前会话的 `PASEO_AGENT_ID` 和
`TOME_PASEO_WORKSPACE`（默认取 `PASEO_WORKSPACE_ID`）。`lite_close.sh` 和 `lite_loop.sh` 仍需显式导出
`TOME_PASEO_WORKSPACE`。运行前 `unset I18N_FULL_REVIEW_CACHE OLDPWD LANES`。
有 ISSUE 的批：读 `batches/N/{input,A,B}.json`，核源码，改译文，
写 `decision.json`，依次跑 `tools/scan_runtime_collisions.py`、`lite_review.py strict N`、`lite_review.py record N`，
再在后台运行 `lite_close.sh N N+1 ... && lite_loop.sh N+1 20`。队列空时 `lite_close.sh` 在 prepare 处报
`nothing pending`，循环以 CLOSE-FAIL 结束，属正常收尾。创建回执不完整时，先按批次和 lane 标签核对 Paseo
中的子 agent；已创建且身份吻合时，把 ID 写入 `/tmp/lite-review/N/agent-LANE` 后接续。重派前确认原 agent 已归档，
把 `/tmp/lite-review/N/*-LANE*` 和该 lane 的旧结果 `/tmp/lite-review/N-LANE.json` 移到 `attempt-1-LANE/`，
用 `LITE_LANE=<lane> tools/lite_dispatch.sh N` 重派；
继续循环前若原批是双审批要 `unset LITE_LANE`。

## 进度

`python3 -B tools/lite_review.py status` 报告：当前单元总数、已审（A）、已审（B）、待审。
最新批次进展与发布对应关系统一维护在 [`handoff.md`](../handoff.md)。

### 2026-11-21 状态

已推进至第 `0575` 批并完成维护期审核架构收敛（状态快照压缩 + `M` 认证 + S2.4 红线阻断门禁 + T2/T3 工具化）。
`lite_review.py status` 当前为：`release_required_units=29,554`、`reviewed_A=29,292`、`reviewed_B=29,292`、`attested_M=259`（`0571–0575` 纯术语/专名回调）、`pending_A=3`（`0571` 中 3 条 `inscriptions.lua` `short_info` 非替换润色，留待 T2 复审）、`pending_AB_incl_M=262`、`pending_B_backfill=0`。
插件已发布至 `v0.3.17`（覆盖至 `0574`），`0575` 及本次工具/证据精简提交暂留本地 `develop`。

### 2026-11-03 状态（历史节点）

当前 29,545 个 release-required 单元 A、B 全部覆盖（`status`：`pending_A` 0、`pending_B_backfill` 0），
第 0001–0316 批，账本 22,533 行（ok 21,580、confirmed 854、advisory 70、rejected 29），维护批 7 个
（0238、0241 按实现改写；0247、0250、0313、0315 命名；0252 组外发现核实）。最终分母、补充行分类与游戏验收仍未做。
