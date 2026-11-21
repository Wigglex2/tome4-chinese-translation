"""Toolchain tests: terminology reject redline gate (S2.4) and lite_review maintenance workflow."""

from __future__ import annotations

import contextlib
from dataclasses import replace
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import audit_dynamic
import lite_review
from i18nlib.config import load_manifest
from i18nlib.errors import ValidationError
from i18nlib.lint import (
    TERMINOLOGY_EXTENDED_FIELDS,
    TERMINOLOGY_FIELDS,
    lint_terminology,
)
from i18nlib.locale_model import LocaleDocument
from i18nlib.terminology import load_terminology_rows


class TerminologyRejectColumnTests(unittest.TestCase):
    def test_lint_and_loader_accept_8_and_9_column_tsv(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tome4-term-cols-") as tmp:
            root = Path(tmp)
            tsv8 = root / "eight.tsv"
            tsv8.write_text(
                "\t".join(TERMINOLOGY_FIELDS)
                + "\n"
                + "global speed\t整体速度\tT.GAME.STAT\tcombat\ttformat\tpreferred\tglobal\t说明\n",
                encoding="utf-8",
            )
            issues8, _ = lint_terminology(tsv8)
            self.assertEqual(issues8, [])
            rows8 = load_terminology_rows(tsv8)
            self.assertEqual(len(rows8), 1)
            self.assertEqual(rows8[0]["reject"], "")

            tsv9 = root / "nine.tsv"
            tsv9.write_text(
                "\t".join(TERMINOLOGY_EXTENDED_FIELDS)
                + "\n"
                + "global speed\t整体速度\tT.GAME.STAT\tcombat\ttformat\tpreferred\tglobal\t说明\t全局速度|全体速度\n",
                encoding="utf-8",
            )
            issues9, _ = lint_terminology(tsv9)
            self.assertEqual(issues9, [])
            rows9 = load_terminology_rows(tsv9)
            self.assertEqual(len(rows9), 1)
            self.assertEqual(rows9[0]["reject"], "全局速度|全体速度")

    def test_lint_and_loader_reject_bad_width_format_and_contradiction(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tome4-term-bad-") as tmp:
            root = Path(tmp)
            # Missing 9th column on a 9-column header
            bad_width = root / "bad_width.tsv"
            bad_width.write_text(
                "\t".join(TERMINOLOGY_EXTENDED_FIELDS)
                + "\n"
                + "global speed\t整体速度\tT.GAME.STAT\tcombat\ttformat\tpreferred\tglobal\t说明\n",
                encoding="utf-8",
            )
            issues, _ = lint_terminology(bad_width)
            self.assertTrue(any(i.code == "terminology-row-width" for i in issues))
            with self.assertRaises(ValidationError):
                load_terminology_rows(bad_width)

            # Empty pipe segment in reject
            bad_pipe = root / "bad_pipe.tsv"
            bad_pipe.write_text(
                "\t".join(TERMINOLOGY_EXTENDED_FIELDS)
                + "\n"
                + "global speed\t整体速度\tT.GAME.STAT\tcombat\ttformat\tpreferred\tglobal\t说明\t全局速度|\n",
                encoding="utf-8",
            )
            issues_pipe, _ = lint_terminology(bad_pipe)
            self.assertTrue(any(i.code == "terminology-reject-format" for i in issues_pipe))

            # Self-contradiction: preferred target matches reject term
            contradiction = root / "contradiction.tsv"
            contradiction.write_text(
                "\t".join(TERMINOLOGY_EXTENDED_FIELDS)
                + "\n"
                + "global speed\t全局速度\tT.GAME.STAT\tcombat\ttformat\tpreferred\tglobal\t说明\t全局速度|全体速度\n",
                encoding="utf-8",
            )
            issues_con, _ = lint_terminology(contradiction)
            self.assertTrue(any(i.code == "terminology-reject-contradiction" for i in issues_con))


class DynamicAuditRejectGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base_manifest = load_manifest()

    def _manifest(self, root: Path, comp_id: str, translation: str) -> object:
        comp = replace(self.base_manifest.components[0], id=comp_id, translation=translation)
        return replace(self.base_manifest, root=root, components=(comp,), terminology="terminology.tsv")

    @staticmethod
    def _doc(logical_path: str, records: list[dict[str, object]]) -> LocaleDocument:
        return LocaleDocument(logical_path=logical_path, sha256="0" * 64, records=tuple(records))

    def _run_main(self, comp_id: str, tsv_rows: str, records: list[dict[str, object]]) -> tuple[int, str, dict]:
        with tempfile.TemporaryDirectory(prefix="tome4-s24-gate-") as tmp:
            root = Path(tmp)
            tsv = root / "terminology.tsv"
            tsv.write_text("\t".join(TERMINOLOGY_EXTENDED_FIELDS) + "\n" + tsv_rows, encoding="utf-8")
            (root / f"{comp_id}.lua").write_text("-- stub\n", encoding="utf-8")
            manifest = self._manifest(root, comp_id, f"{comp_id}.lua")
            doc = self._doc(f"{comp_id}.lua", records)
            out_dir = root / "audit_out"
            stderr_buf = io.StringIO()
            stdout_buf = io.StringIO()
            with (
                patch.object(audit_dynamic, "load_translation_documents", return_value={comp_id: doc}),
                contextlib.redirect_stdout(stdout_buf),
                contextlib.redirect_stderr(stderr_buf),
            ):
                rc = audit_dynamic.main(
                    manifest=manifest,
                    loader=object(),  # type: ignore[arg-type]
                    terminology_path=tsv,
                    output_dir=out_dir,
                )
            report = json.loads((out_dir / "audit_dynamic.json").read_text(encoding="utf-8"))
            return rc, stderr_buf.getvalue(), report

    def test_blocks_global_speed_regression_in_tformat(self) -> None:
        tsv = "global speed\t整体速度\tT.GAME.STAT\tcombat\ttformat\tpreferred\tglobal\t说明\t全局速度|全体速度\n"
        rc, err, rep = self._run_main(
            "tome",
            tsv,
            [
                {
                    "kind": "translation",
                    "source": "Increase your global speed by %d%%.",
                    "target": "提高你的全局速度 %d%%。",
                    "source_tag": "tformat",
                }
            ],
        )
        self.assertEqual(rc, 1)
        self.assertEqual(rep["s2_4_rejected"]["count"], 1)
        self.assertIn("全局速度", err)

    def test_gunslinger_blocks_birth_class_but_allows_npc_entity_name(self) -> None:
        tsv = "Gunslinger\t枪手\tT.GAME.CLASS\tclasses\tbirth descriptor name\tpreferred\tdlc\t职业名\t快枪手\n"
        # NPC entity name "steam giant gunslinger" -> "蒸汽巨人快枪手" MUST PASS (exit 0)
        rc_ok, _, rep_ok = self._run_main(
            "orcs",
            tsv,
            [
                {
                    "kind": "translation",
                    "source": "steam giant gunslinger",
                    "target": "蒸汽巨人快枪手",
                    "source_tag": "entity name",
                },
                {
                    "kind": "translation",
                    "source": "Gunslinger",
                    "target": "枪手",
                    "source_tag": "birth descriptor name",
                },
            ],
        )
        self.assertEqual(rc_ok, 0)
        self.assertEqual(rep_ok["s2_4_rejected"]["count"], 0)

        # Birth descriptor "Gunslinger" -> "快枪手" MUST BLOCK (exit 1)
        rc_fail, err_fail, rep_fail = self._run_main(
            "orcs",
            tsv,
            [
                {
                    "kind": "translation",
                    "source": "Gunslinger",
                    "target": "快枪手",
                    "source_tag": "birth descriptor name",
                }
            ],
        )
        self.assertEqual(rc_fail, 1)
        self.assertEqual(rep_fail["s2_4_rejected"]["count"], 1)
        self.assertIn("快枪手", err_fail)

    def test_nil_tag_blocks_stralite_across_any_tag(self) -> None:
        tsv = "stralite\t蓝锆石\tT.GAME.ENTITY\titems\tnil\tpreferred\tglobal\t材质\t斯莱特|蓝皓石\n"
        rc, err, rep = self._run_main(
            "tome",
            tsv,
            [
                {
                    "kind": "translation",
                    "source": "stralite greatsword",
                    "target": "蓝皓石巨剑",
                    "source_tag": "entity name",
                }
            ],
        )
        self.assertEqual(rc, 1)
        self.assertEqual(rep["s2_4_rejected"]["count"], 1)
        self.assertIn("蓝皓石", err)


class LiteReviewWorkflowTests(unittest.TestCase):
    @staticmethod
    def _fake_unit(uid: str, rev: str, path: str, ordinal: int, section: str, source: str, target: str, tag: str = "_t") -> dict:
        return {
            "unit_id": uid,
            "revision_key": rev,
            "disposition": "release-required",
            "line": ordinal + 1,
            "occurrence": {
                "translation_path": path,
                "document_ordinal": ordinal,
                "section": section,
                "source": source,
                "target": target,
                "source_tag": tag,
                "args_order": None,
                "special": None,
            },
        }

    def test_compact_preserves_exact_equivalence_and_attest_keeps_m_separate_from_ab(self) -> None:
        u1 = self._fake_unit("1" * 64, "r1", "mod-tome.lua", 1, "mod-tome/a.lua", "Alpha", "甲")
        u2 = self._fake_unit("2" * 64, "r2", "mod-tome.lua", 2, "mod-tome/a.lua", "Beta", "乙")
        u3 = self._fake_unit("3" * 64, "r3", "mod-tome.lua", 3, "mod-tome/a.lua", "Gamma", "丙")
        live = [u1, u2, u3]

        with tempfile.TemporaryDirectory(prefix="tome4-lite-compact-") as tmp:
            root = Path(tmp)
            lite = root / "evidence/lite-review"
            lite.mkdir(parents=True)
            seed = lite / "seed-R296.json"
            snap = lite / "state-snapshot.json"
            ledger = lite / "ledger.jsonl"

            # u1 reviewed by A+B in seed; stale unit in seed should be dropped by compact
            seed.write_text(
                json.dumps({
                    "units": [
                        {"unit_id": u1["unit_id"], "revision_key": "r1", "A": True, "B": True},
                        {"unit_id": "9" * 64, "revision_key": "stale", "A": True, "B": True},
                        {"unit_id": u2["unit_id"], "revision_key": "r2", "A": False, "B": False},
                    ]
                }),
                encoding="utf-8",
            )
            ledger.write_text("", encoding="utf-8")

            with (
                patch.object(lite_review, "ROOT", root),
                patch.object(lite_review, "LITE", lite),
                patch.object(lite_review, "SNAPSHOT", snap),
                patch.object(lite_review, "SEED", seed),
                patch.object(lite_review, "LEDGER", ledger),
                patch.object(lite_review, "units", return_value=live),
            ):
                # Compact seed -> state-snapshot.json
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    lite_review.compact()
                res = json.loads(buf.getvalue())
                self.assertTrue(res["equivalence_verified"])
                self.assertEqual(res["snapshot_units"], 1)
                self.assertEqual(res["reviewed_A"], 1)
                self.assertEqual(res["reviewed_B"], 1)
                self.assertEqual(res["pending_A"], 2)
                self.assertEqual(ledger.read_text(encoding="utf-8"), "")

                # Attest u2 as M (excluding u3)
                excl = root / "excl.txt"
                excl.write_text(u3["unit_id"] + "\n", encoding="utf-8")
                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    lite_review.attest("M-test", all_pending=True, exclude_file=str(excl), reason="test callback")
                done = lite_review.reviewed()
                self.assertIn((u2["unit_id"], "r2"), done["M"])
                self.assertNotIn((u2["unit_id"], "r2"), done["A"])
                self.assertNotIn((u2["unit_id"], "r2"), done["B"])
                pend = lite_review.pending(live, done, "A")
                self.assertEqual([u["unit_id"] for u in pend], [u3["unit_id"]])

                # Compact again preserves M lane separately from A/B
                buf3 = io.StringIO()
                with contextlib.redirect_stdout(buf3):
                    lite_review.compact()
                res3 = json.loads(buf3.getvalue())
                self.assertEqual(res3["reviewed_A"], 1)
                self.assertEqual(res3["reviewed_B"], 1)
                self.assertEqual(res3["attested_M"], 1)
                self.assertEqual(res3["pending_A"], 1)

    def test_record_omits_empty_decision_only_on_zero_issue_and_full_coverage(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tome4-lite-record-") as tmp:
            root = Path(tmp)
            lite = root / "evidence/lite-review"
            scratch = root / ".artifacts/i18n/lite-review/batches"
            bdir = scratch / "0600"
            bdir.mkdir(parents=True)
            ledger = lite / "ledger.jsonl"

            inp = {
                "batch": "0600",
                "lanes": ["A", "B"],
                "entries": [
                    {"id": "111111111111", "unit_id": "1" * 64, "revision_key": "r1", "section": "mod-tome/a.lua"},
                    {"id": "222222222222", "unit_id": "2" * 64, "revision_key": "r2", "section": "mod-tome/a.lua"},
                ],
            }
            (bdir / "input.json").write_text(json.dumps(inp), encoding="utf-8")

            with (
                patch.object(lite_review, "ROOT", root),
                patch.object(lite_review, "LITE", lite),
                patch.object(lite_review, "SCRATCH", scratch),
                patch.object(lite_review, "LEDGER", ledger),
            ):
                # Missing verdict in lane B -> must fail
                (bdir / "A.json").write_text(json.dumps({"lane": "A", "verdicts": [
                    {"id": "111111111111", "verdict": "OK"}, {"id": "222222222222", "verdict": "OK"}
                ]}), encoding="utf-8")
                (bdir / "B.json").write_text(json.dumps({"lane": "B", "verdicts": [
                    {"id": "111111111111", "verdict": "OK"}
                ]}), encoding="utf-8")
                with self.assertRaises(SystemExit):
                    lite_review.record("0600")

                # ISSUE without decision.json -> must fail
                (bdir / "B.json").write_text(json.dumps({"lane": "B", "verdicts": [
                    {"id": "111111111111", "verdict": "OK"}, {"id": "222222222222", "verdict": "ISSUE"}
                ]}), encoding="utf-8")
                with self.assertRaises(SystemExit):
                    lite_review.record("0600")

                # Full 100% coverage & 0 ISSUE without decision.json -> succeeds!
                (bdir / "B.json").write_text(json.dumps({"lane": "B", "verdicts": [
                    {"id": "111111111111", "verdict": "OK"}, {"id": "222222222222", "verdict": "OK"}
                ]}), encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    lite_review.record("0600")
                lines = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
                self.assertEqual(len(lines), 2)
                self.assertTrue(all(r["host"] == "ok" for r in lines))
                self.assertFalse((lite / "batches/0600/decision.json").exists())

    def test_prepare_expands_runtime_keys_without_exposing_old_target(self) -> None:
        u1 = self._fake_unit("a" * 64, "ra", "mod-tome.lua", 1, "mod-tome/dialogs/Birther.lua", "Dismiss", "遣散", "_t")
        u2 = self._fake_unit("b" * 64, "rb", "engine.lua", 1, "engine/dialogs/Party.lua", "Dismiss", "关闭", "_t")
        u3 = self._fake_unit("c" * 64, "rc", "mod-tome.lua", 2, "mod-tome/dialogs/Birther.lua", "Cancel", "取消", "_t")
        live = [u1, u2, u3]

        with tempfile.TemporaryDirectory(prefix="tome4-lite-prepare-") as tmp:
            root = Path(tmp)
            lite = root / "evidence/lite-review"
            scratch = root / ".artifacts/i18n/lite-review/batches"
            unit_list = root / "units.txt"
            unit_list.write_text(u1["unit_id"] + "\n", encoding="utf-8")

            with (
                patch.object(lite_review, "ROOT", root),
                patch.object(lite_review, "LITE", lite),
                patch.object(lite_review, "SCRATCH", scratch),
                patch.object(lite_review, "SNAPSHOT", lite / "state-snapshot.json"),
                patch.object(lite_review, "SEED", lite / "seed-R296.json"),
                patch.object(lite_review, "LEDGER", lite / "ledger.jsonl"),
                patch.object(lite_review, "units", return_value=live),
                patch.object(lite_review, "source_text", return_value=(None, "fake/src.lua")),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                lite_review.prepare("0601", 80, None, str(unit_list), lane="A")

            inp = json.loads((scratch / "0601/input.json").read_text(encoding="utf-8"))
            self.assertEqual(inp["lanes"], ["A"])
            # Both "Dismiss" occurrences across mod-tome.lua and engine.lua were included!
            self.assertEqual({e["unit_id"] for e in inp["entries"]}, {u1["unit_id"], u2["unit_id"]})
            # Blindness check: no old_target, diff, reason, or preferred hint leaked
            for e in inp["entries"]:
                for forbidden in ("old_target", "diff", "reason", "preferred", "attested_M"):
                    self.assertNotIn(forbidden, e)


if __name__ == "__main__":
    unittest.main()
