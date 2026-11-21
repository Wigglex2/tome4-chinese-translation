# Evidence 目录边界说明（2026-11-20 精简版）

`evidence/` 仅跟踪**小体积、不可由源码/Git 重算、会被持续或未来决策消费**的产物；
过程日志、模型原始输出、提示词与大型快照一律写入已被 `.gitignore` 忽略的 `.artifacts/`。

## 当前保留内容

| 目录 / 文件 | 用途 | 性质 |
|---|---|---|
| `evidence/releases/` | 插件发布凭据（`addon-0.3.x.json`）与发布说明 | 发布审计与版本绑定 |
| `evidence/lite-review/{seed-R296.json,ledger.jsonl,full-gates.json,repairs/}` | 轻量双审增量状态机、R296 起点快照与完整门禁记录 | 现行工具运行态 |
| `evidence/lite-review/batches/NNNN/{decision.json,maintenance.json,gates.json}` | 每批人工裁决、维护批授权与门禁结果（`input.json`/`prompt-*.txt`/`*.raw.txt`/`A.json`/`B.json`/`strict-result.json` 改写 `.artifacts/i18n/lite-review/batches/NNNN/`） | 不可重生成的人工裁决 |
| `evidence/quality/semantic-claim-regressions-v1.json` | 机制回归严格登记表 | CI 门禁硬依赖 |
| `evidence/quality/*-202611*` | 2026-11 现行阶段的抽样质量评估、死键扫描与专项复查报告 | 质量基线与裁决依据 |

## 历史归档查询

2026-11-20 清理移出了已冻结或已淘汰流水线的历史树（`full-review/`、`production-review-v2-lite/`、
`translation-audit/`、`spotchecks/`、`plan-review/`、`reconciliations/`、2026-08 至 10 月旧 `quality/`
窗口与已关闭 `lite-review` 批次过程日志）。完整历史快照保留在带注释的本地标签：

```bash
git show archive/evidence-pre-cleanup-20261120
git ls-tree -r --name-only archive/evidence-pre-cleanup-20261120 -- evidence/
```
