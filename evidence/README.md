# Evidence 目录边界说明（2026-11-21 维护期架构版）

`evidence/` 仅跟踪**小体积、不可由源码/Git 重算、会被持续或未来决策消费**的产物；
过程日志、模型原始输出、提示词、子集门禁与抽检原料包一律写入已被 `.gitignore` 忽略的 `.artifacts/`。

## 当前保留内容（约 17 MB / 1,012 文件）

| 目录 / 文件 | 用途 | 性质 |
|---|---|---|
| `evidence/releases/` | 插件发布凭据（`addon-0.3.x.json`）与发布说明 | 发布审计与版本绑定 |
| `evidence/lite-review/state-snapshot.json` | 压缩后的全库在世单元基线快照（schema v2，区分 `A`/`B`/`M`） | 现行工具运行态 |
| `evidence/lite-review/ledger.jsonl` | 自上次 `compact` 起的增量处置账本（`AB` / 单路 / `M` 维护者认证） | 现行工具运行态 |
| `evidence/lite-review/full-gates.json` + 对应锚点 `batches/0549/gates.json` | 最近一次完整 `ci-gates.sh` PASS 的工具树锚点（子集与失败门禁写 `.artifacts/`） | 门禁升级判定依据 |
| `evidence/lite-review/batches/NNNN/{decision.json,maintenance.json}` | 仅保留非空人工裁决（含 ISSUE 裁决）与维护批授权记录；0 ISSUE 批次不写空 `decision.json` | 不可重生成的人工裁决 |
| `evidence/quality/semantic-claim-regressions-v1.json` | 机制回归严格登记表 | CI 门禁硬依赖 |
| `evidence/quality/sample-*.md` 与 `2026-11` 专题/实测摘要（仅保留 `REPORT.md`/`ADJUDICATION.md`） | 周期性 T3 抽检报告与质量基线摘要（截图/原始日志已迁出） | 质量基线与裁决依据 |

## 历史归档查询

2026-11-20/21 清理移出了已冻结或已淘汰流水线的历史树（`full-review/`、`production-review-v2-lite/`、
`translation-audit/`、`spotchecks/`、`plan-review/`、`reconciliations/`、2026-08 至 10 月旧 `quality/`
窗口、旧 `seed-R296.json`、122 个空 `decision.json`、400 个历史 `gates.json`、已关闭批次过程日志及
`live-test-202611*` 原始截图与过程日志）。完整历史快照保留在带注释的本地标签：

```bash
git show archive/evidence-pre-cleanup-20261120
git ls-tree -r --name-only archive/evidence-pre-cleanup-20261120 -- evidence/
```
