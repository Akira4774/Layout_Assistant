from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import os
import shutil
import zipfile

from layout_helper import eda
from layout_helper.source import decode, encode
from layout_helper.workspace import Workspace


SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "pcb1"
BOARD = SAMPLE / "pcb" / "标准版.epcb2"


class ProjectCompatibilityTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = Workspace(self.root / "home")

    def test_real_board_opens_audits_and_previews_without_rewriting_source(self):
        original = BOARD.read_bytes()
        for path in (SAMPLE, next(SAMPLE.glob("*.eprj3")), BOARD):
            with self.subTest(path=path):
                state = self.work.select(str(path))
                self.assertEqual(state["board"]["title"], "标准版")
                self.assertEqual(state["board"]["parts"], 13)
                self.assertTrue(self.work.require().schematic)
        self.assertTrue(self.work.audit()["findings"])
        preview = self.work.preview("labels")
        self.assertIn(("P1", "3", "SCL"), [(t["ref"], t["pin"], t["label"]) for t in preview["targets"]])
        self.assertIsNotNone(preview["after"])
        self.assertEqual(BOARD.read_bytes(), original)

    def test_archive_with_windows_board_and_no_final_newline(self):
        archive = self.root / "控制板.epro2"
        original = b"\xef\xbb\xbf" + BOARD.read_bytes().replace(b"\n", b"\r\n")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for path in SAMPLE.rglob("*"):
                if path.suffix in (".eprj3", ".esch2", ".epcb2"):
                    bundle.writestr(path.relative_to(SAMPLE.parent).as_posix(),
                                    original if path == BOARD else path.read_bytes())
        state = self.work.select(str(archive))
        self.assertTrue(self.work.require().schematic)
        self.assertGreater(self.work.preview("labels")["created"], 0)
        draft = self.work.pending[2].raw
        self.assertTrue(draft.startswith(original + b"|\r\n"))
        self.assertNotIn(b"\n", draft.replace(b"\r\n", b""))
        self.assertTrue(draft.endswith(b"}"))
        self.assertEqual(Path(state["path"]).read_bytes(), original)

    @skipUnless(os.getenv("LAYOUT_HELPER_TEST_EDA"), "requires the official CLI")
    def test_official_validation_on_real_project_copy_and_exact_restore(self):
        project = shutil.copytree(SAMPLE, self.root / "工程副本")
        board = project / BOARD.relative_to(SAMPLE)
        original = board.read_bytes()
        self.work.select(str(project))
        preview = self.work.preview("labels")
        self.assertGreater(preview["created"], 0)
        result = self.work.apply()
        snapshot = Path(result["backup"])
        self.assertEqual(snapshot.read_bytes(), original)
        self.assertNotEqual(board.read_bytes(), original)
        self.work.select(str(project))
        self.assertEqual(self.work.preview("labels")["created"], 0)
        self.work.snapshot(snapshot.name, restore=True)
        self.assertEqual(board.read_bytes(), original)


class RecordCompatibilityTests(TestCase):
    def test_only_complete_last_object_may_omit_separator(self):
        for family in ("PCB", "SCH_PAGE"):
            with self.subTest(family=family):
                head = '{"type":"DOCHEAD"}||{"docType":"' + family + '"}|'
                last = '{"type":"META"}||{"title":"A||B|"}'
                sections = decode("\ufeff" + head + "\r\n" + last + "\r\n \t\r\n")
                self.assertEqual(sections[0].rows[0].data["title"], "A||B|")
                self.assertEqual(encode(sections), head + "\n" + last + "|\n")

    def test_incomplete_records_and_missing_interior_separators_still_fail(self):
        head = '{"type":"DOCHEAD"}||{"docType":"PCB"}|\n'
        prefix = '{"type":"META"}||'
        for payload in ("", '{"title":"truncated"', "null", "{}extra", "{}\n" + prefix + "{}|"):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "第 2 行"):
                decode(head + prefix + payload)
        self.assertTrue(decode(head + '{"type":"POUR"}|||')[0].rows[0].raw.endswith("|||"))

    def test_damaged_project_identifies_the_file_and_line(self):
        with TemporaryDirectory() as temp:
            project = Path(temp)
            board = project / "板.epcb2"
            sch = project / "sch" / "电源.esch2"
            sch.parent.mkdir()
            board.write_bytes(b"bad")
            sch.write_bytes(b"\r\nbad")
            work = Workspace(project)
            with self.assertRaisesRegex(ValueError, r"电源\.esch2.*第 2 行"):
                work.select(str(project))
            sch.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, r"板\.epcb2.*第 1 行"):
                work.select(str(project))


class LegacyValidationTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.original = Path(temp.name) / "before.epcb2"
        self.draft = Path(temp.name) / "after.epcb2"
        self.original.write_bytes(b'{"type":"META"}||{"title":"A"}|')
        self.draft.write_bytes(self.original.read_bytes())
        self.issue = dict(severity="error", code="SCHEMA_REQUIRED", fileLine=1,
                          docType="PCB", type="META", field="source")
        self.strict = dict(ok=False, problems=[self.issue])
        self.compat = dict(ok=True, problems=[dict(self.issue, severity="warning")])

    def test_only_identical_known_gaps_are_allowed_on_write_not_on_validate(self):
        with patch.object(eda, "_validate_cli", return_value=self.strict):
            with self.assertRaises(ValueError):
                eda.validate(self.original)
        checks = [self.strict, self.strict, self.compat, self.compat]
        with patch.object(eda, "_validate_cli", side_effect=checks):
            self.assertEqual(eda.validate(self.draft, self.original)["mode"], "legacy")
        self.draft.write_bytes(b'{"type":"META"}||{"title":"B"}|')
        with patch.object(eda, "_validate_cli", side_effect=checks), self.assertRaises(ValueError):
            eda.validate(self.draft, self.original)

    def test_other_documents_errors_and_new_warnings_are_refused(self):
        other = dict(ok=False, problems=[dict(self.issue, docType="FOOTPRINT")])
        extra = dict(ok=False, problems=[self.issue, dict(self.issue, code="REF_DANGLING")])
        warning = dict(ok=True, problems=[*self.compat["problems"], dict(severity="warning", code="NEW")])
        for checks in ([other, other, self.compat, self.compat],
                       [self.strict, extra, self.compat, self.compat],
                       [self.strict, self.strict, self.compat, warning],
                       [self.strict, self.strict, self.strict, self.compat]):
            with self.subTest(checks=checks), patch.object(eda, "_validate_cli", side_effect=checks):
                with self.assertRaises(ValueError):
                    eda.validate(self.draft, self.original)
