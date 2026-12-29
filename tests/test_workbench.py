from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest import TestCase, skipUnless
import json
import os
import shutil
import zipfile

from layout_helper.server import Workbench
from layout_helper.workspace import Workspace


DEMO = Path(__file__).resolve().parents[1] / "layout_helper" / "web" / "demo.epcb2"


class WorkspaceTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = Workspace(self.root / "home")
        self.board = self.root / "sensor.epcb2"
        shutil.copyfile(DEMO, self.board)

    def test_inspection_counts_only_same_side_silk_and_reports_mil_as_mm(self):
        self.work.select(str(self.board))
        report = self.work.audit({"pair_mm": .25})
        self.assertEqual(report["counts"], {"silk": 1, "corner": 1, "decouple": 0, "pair": 1, "ground": 0})
        self.assertEqual(report["findings"][0]["refs"], ["text-overlap-a", "text-overlap-b"])
        self.assertEqual(report["pairs"][0]["delta_mm"], 1.778)
        self.assertEqual(self.work.audit()["counts"]["pair"], 0)

    def test_previews_improve_visible_board_without_writing(self):
        self.work.select(str(self.board))
        before = self.board.read_bytes()
        draft = self.work.preview("chamfer")
        self.assertEqual((draft["updated"], draft["created"]), (2, 1))
        self.assertIn([(390, 210), (420, 240)], [s["p"] for s in draft["after"]["shapes"]])
        self.assertEqual(self.work.preview("silk")["updated"], 1)
        self.assertEqual(self.board.read_bytes(), before)
        self.assertFalse(self.work.snapshots())

    def test_chamfer_keeps_locked_trace_and_respects_a_board_cutout(self):
        lines = self.board.read_text(encoding="utf-8").splitlines()
        locked = [line.replace('"locked":false', '"locked":true') if '"id":"corner-b"' in line else line
                  for line in lines]
        self.board.write_text("\n".join(locked), encoding="utf-8")
        self.work.select(str(self.board))
        self.assertIsNone(self.work.preview("chamfer")["after"])
        outline = next(line for line in lines if '"demo-outline"' in line)
        cutout = outline.replace('demo-outline', 'demo-cutout').replace(
            '[0,0,"L",1100,0,1100,700,0,700,0,0]', '[397,218,"L",405,218,405,226,397,226,397,218]')
        self.board.write_text("\n".join([*lines, cutout]), encoding="utf-8")
        self.work.select(str(self.board))
        self.assertIsNone(self.work.preview("chamfer")["after"])

    def test_stale_preview_is_refused_before_overwriting(self):
        self.work.select(str(self.board))
        self.work.preview("chamfer")
        edited = self.board.read_bytes() + b"\n"
        self.board.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, "预览之后已修改"):
            self.work.apply()
        self.assertEqual(self.board.read_bytes(), edited)
        self.assertFalse(self.work.snapshots())

    def test_demo_is_read_only_and_can_export_preview_comparison(self):
        self.assertTrue(self.work.demo()["readOnly"])
        with self.assertRaisesRegex(ValueError, "先预演"):
            self.work.export(str(self.root / "before.html"), compare=True)
        self.work.preview("chamfer")
        with self.assertRaisesRegex(ValueError, "仅供预演"):
            self.work.apply()
        html = Path(self.work.export(str(self.root / "diff.html"), compare=True)).read_text(encoding="utf-8")
        self.assertIn("变更前", html)
        self.assertIn("变更后", html)
        self.assertIn("胡太志", html)
        self.assertIn("拐角检查：0 项（原 1 项）", html)
        self.assertTrue(Path(self.work.export(str(self.root / "drawing.svg"))).read_bytes().startswith(b"<svg"))

    def test_directory_zip_selects_multiple_boards_without_reimporting(self):
        archive = self.root / "project.epro2"
        with zipfile.ZipFile(archive, "w") as out:
            out.writestr("Sensor/project.eprj3", "{}")
            for name in ("A", "B"):
                out.write(self.board, f"Sensor/pcb/{name}.epcb2")
        original = archive.read_bytes()
        first = self.work.select(str(archive))
        self.assertEqual(len(first["files"]), 2)
        second = self.work.select(str(archive), 1)
        self.assertEqual(first["files"], second["files"])
        self.assertTrue(second["path"].endswith("B.epcb2"))
        self.assertEqual(archive.read_bytes(), original)

    def test_zip_parent_traversal_is_refused(self):
        archive = self.root / "invalid.epro2"
        with zipfile.ZipFile(archive, "w") as out:
            out.writestr("../escaped.epcb2", "bad")
        with self.assertRaisesRegex(ValueError, "不安全的路径"):
            self.work.select(str(archive))
        self.assertFalse(any(self.root.rglob("escaped.epcb2")))

    @skipUnless(os.getenv("LAYOUT_HELPER_TEST_EDA"), "set LAYOUT_HELPER_TEST_EDA=1 for the official CLI test")
    def test_official_validation_backup_and_byte_exact_restore(self):
        original = b"\xef\xbb\xbf" + self.board.read_bytes().replace(b"\n", b"\r\n")
        self.board.write_bytes(original)
        self.work.select(str(self.board))
        self.assertEqual(self.work.validate()["mode"], "strict")
        self.work.preview("chamfer")
        result = self.work.apply()
        snapshot = Path(result["backup"])
        self.assertEqual(snapshot.read_bytes(), original)
        self.assertEqual(self.work.audit()["counts"]["corner"], 0)
        self.work.snapshot(snapshot.name, restore=True)
        self.assertEqual(self.board.read_bytes(), original)
        self.assertEqual(self.work.audit()["counts"]["corner"], 1)


class LoopbackTests(TestCase):
    def test_mutable_commands_require_matching_origin_and_token(self):
        with TemporaryDirectory() as temp, Workbench(0, Path(temp)) as app:
            thread = Thread(target=app.serve_forever, daemon=True)
            thread.start()
            try:
                with urlopen(app.origin + "/", timeout=5) as res:
                    self.assertIn("Layout 助手", res.read().decode())
                url = app.origin + "/command"
                payload = json.dumps({"command": "demo"}).encode()
                headers = {"Content-Type": "application/json"}
                with self.assertRaises(HTTPError) as missing:
                    urlopen(Request(url, payload, headers), timeout=5)
                self.assertEqual(missing.exception.code, 403)
                missing.exception.close()
                headers["X-Workbench-Token"] = app.token
                with self.assertRaises(HTTPError) as wrong_origin:
                    urlopen(Request(url, payload, {**headers, "Origin": "http://example.invalid"}), timeout=5)
                self.assertEqual(wrong_origin.exception.code, 403)
                wrong_origin.exception.close()
                with urlopen(Request(url, payload, {**headers, "Origin": app.origin}), timeout=5) as res:
                    self.assertTrue(json.load(res)["data"]["readOnly"])
            finally:
                app.shutdown()
                thread.join(5)
