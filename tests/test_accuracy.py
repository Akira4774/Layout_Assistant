from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from layout_helper.board import Board, Part, Shape
from layout_helper.power import is_ground, is_power
from layout_helper.review import inspect, inspect_decoupling, inspect_ground, regulator
from layout_helper.source import Row, Section
from layout_helper.workspace import Workspace


def section(family, *rows, uuid="fixture"):
    return Section(Row({"type": "DOCHEAD"}, {"docType": family, "uuid": uuid}), list(rows))


def row(kind, key, /, **data):
    return Row({"type": kind, "id": key}, data)


def symbol(uid, pin_name):
    return section("SYMBOL",
                   row("ATTR", "n", parentId="pin", key="Pin Number", value="1"),
                   row("ATTR", "v", parentId="pin", key="Pin Name", value=pin_name), uuid=uid)


class BindingTests(TestCase):
    def test_unique_id_wins_over_reused_designator_and_follows_block(self):
        pcb = section("PCB", row("COMPONENT", "pcb1", x=10, y=20,
                      attrs={"Designator": "U5", "Unique ID": "same"}))
        page = section("SCH_PAGE",
                       row("RECT", "frame", dotX1=0, dotX2=500, dotY1=400, dotY2=0),
                       row("TEXT", "label", x=100, y=0, value="电源输入"),
                       row("COMPONENT", "old", x=120, y=180),
                       row("COMPONENT", "other", x=620, y=180))
        for key, ref, uid, sym in [("old", "U1", "same", "reg"), ("other", "U5", "other", "led")]:
            for field, value in [("Designator", ref), ("Unique ID", uid), ("Symbol", sym)]:
                page.rows.append(row("ATTR", key+field, parentId=key, key=field, value=value))
        board = Board([pcb], [page, symbol("reg", "VIN"), symbol("led", "EN")])
        self.assertEqual(board.parts["pcb1"].pins, {"1": "VIN"})
        self.assertEqual(board.blocks, {"U5": "电源输入"})

    def test_ambiguous_designator_does_not_use_last_sheet(self):
        pcb = section("PCB", row("COMPONENT", "a", x=0, y=0, attrs={"Designator": "IC1"}))
        sheets = [section("SCH_PAGE", row("COMPONENT", "sym", x=1, y=2),
                          row("ATTR", "d", parentId="sym", key="Designator", value="IC1"),
                          row("ATTR", "s", parentId="sym", key="Symbol", value=sym), uuid=sym+"-page")
                  for sym in ("foo", "bar")]
        board = Board([pcb], [*sheets, symbol("foo", "IN"), symbol("bar", "OUT")])
        self.assertEqual(board.parts["a"].pins, {})

    def test_conflicting_unique_ids_must_not_bind_by_designator(self):
        pcb = section("PCB", row("COMPONENT", "a", x=0, y=0, attrs={"Designator": "U1", "Unique ID": "pcb"}))
        page = section("SCH_PAGE", row("COMPONENT", "b", x=1, y=2,
                       attrs={"Designator": "U1", "Unique ID": "other", "Symbol": "foo"}))
        board = Board([pcb], [page, symbol("foo", "OUT")])
        self.assertEqual(board.parts["a"].pins, {})
        self.assertTrue(any("U1" in n for n in inspect(board)["notices"]))


def pad(key, pin, net, x=0):
    return Shape(key, "焊盘", 1, [(x-1,-1),(x+1,-1),(x+1,1),(x-1,1)], pin=pin, net=net)


class SupplyTests(TestCase):
    def test_real_modules_report_external_pins_not_missing_internal_caps(self):
        with TemporaryDirectory() as home:
            work = Workspace(Path(home))
            work.select(str(Path(__file__).resolve().parents[1] / "examples" / "pcb1"))
            report = work.audit()
            self.assertEqual(report["counts"]["decouple"], 0)
            parts = {p["ref"]:p for p in report["components"]}
            self.assertEqual(parts["U12"]["role"], "开关")
            self.assertEqual(parts["电机1"]["role"], "连接器")
            self.assertEqual(parts["P1"]["role"], "模块")
            self.assertEqual(parts["U13"]["role"], "电源模块")
            self.assertEqual(parts["驱动模块"]["schematic_ref"], "U5")
            self.assertEqual([q["pin"] for q in parts["驱动模块"]["power_inputs"]], ["1","2"])
            self.assertEqual([q["pin"] for q in parts["U3"]["power_inputs"]], ["18","20","38"])
            vin, = parts["U13"]["power_inputs"]
            self.assertEqual((vin["pin"],vin["net"],len(set(vin["pads"]))), ("1","+12V",2))
            part = next(p for p in work.doc.board.parts.values() if p.ref == "U13")
            self.assertEqual(regulator(part), "开关电源")
            self.assertTrue(any("模块" in n for n in report["notices"]))
            html = Path(work.export(str(Path(home) / "report.html"))).read_text(encoding="utf-8")
            self.assertIn("器件识别与供电脚", html)
            self.assertIn("VIN → +12V（2 个焊盘）", html)
            self.assertIn("开关电源", html)
            self.assertTrue(any("PB9 ·" in f["detail"] and "5.18 毫米" in f["detail"] for f in report["findings"]))

    def test_control_signals_are_not_rails_or_supply_inputs(self):
        for signal in ("VDD_EN", "VIN_SENSE", "VBUS_DET", "1", "+IN"):
            self.assertFalse(is_power(signal), signal)
        for rail in ("+5V", "3V3", "VCCIO", "VDDA", "AVDD_1V8"):
            self.assertTrue(is_power(rail), rail)
        self.assertTrue(is_ground("VSSA"))
        self.assertFalse(is_ground("BACKGROUND"))
        board = Board([section("PCB")])
        board.parts["u"] = Part("u", "U1", "MCU", (0,0), 1,
            [pad("det","1","+5V"), pad("en","2","VCC"), pad("bk","3","VCC"), pad("v","4","VCC")],
            {"1":"VBUS_DET", "2":"VDD_EN", "3":"VBAT", "4":"VDD"})
        self.assertEqual([f.refs for f in inspect_decoupling(board,50)], [["v"]])

    def test_bare_ic_group_by_pin_and_net_and_prefer_pin_function(self):
        board = Board([section("PCB")])
        board.parts["u"] = Part("u", "U4", "MPU6050", (0,0), 1,
            [pad("a","1","LocalRail"),pad("b","1","LocalRail",300),pad("c","2","LocalRail"),
             pad("en","3","+5V"),pad("io","4","VCC"),pad("out","5","VCC"),
             pad("alt","1","+5V"),pad("unknown","6","3V3"),pad("num","7","1")],
            {"1":"VDDA", "2":"VDD", "3":"EN", "4":"PA0", "5":"VOUT"})
        findings = inspect_decoupling(board, 50)
        self.assertEqual([f.refs for f in findings], [["a","b"],["c"],["alt"],["unknown"]])
        board.parts["c"] = Part("c", "滤波", "100n", (300,0), 1,
                                [pad("cap","1","LocalRail",320), pad("g","2","GND",340)], {}, schematic_ref="C8")
        findings = inspect_decoupling(board, 50)
        self.assertEqual([f.refs for f in findings], [["c","cap"],["alt"],["unknown"]])
        self.assertEqual(findings[0].title, "去耦电容距离偏大")

    def test_no_plane_is_not_a_zero_percent_measurement(self):
        board = Board([section("PCB")])
        board.parts["u"] = Part("u", "U4", "AMS1117", (0,0), 1,
            [pad("in","1","+5V"),pad("g","2","GND"),pad("out","3","+3V3")],
            {"1":"IN", "2":"GND", "3":"OUT"})
        self.assertEqual(inspect_ground(board), [])
        self.assertTrue(any("地覆铜" in text for text in inspect(board)["notices"]))

    def test_unrelated_ground_domain_cannot_cover_regulator(self):
        board = Board([section("PCB")])
        board.parts["u"] = Part("u", "U4", "AMS1117", (0,0), 1,
            [pad("in","1","+5V"),pad("g","2","PGND"),pad("out","3","+3V3")],
            {"1":"IN", "2":"GND", "3":"OUT"})
        board.shapes = [plane(-10,10,"AGND")]
        self.assertTrue(any("PGND" in f.detail and "覆盖 0%" in f.detail for f in inspect_ground(board)))
        board.shapes.append(plane(-10,10,"PGND"))
        self.assertFalse(any("采样覆盖" in f.detail for f in inspect_ground(board)))


def plane(left, right, net="GND", layer=2):
    ring = [(left,-10),(right,-10),(right,10),(left,10)]
    return Shape(str(left), "覆铜", layer, ring, net=net, rings=[ring])


class ReferenceTests(TestCase):
    def test_off_center_hole_in_long_trace_located_and_measured(self):
        board = Board([section("PCB")])
        copper = plane(0,5000)
        copper.rings.append([(60,-5),(100,-5),(100,5),(60,5)])
        board.shapes = [copper, Shape("clk","走线",1,[(1,0),(4999,0)],net="CLK")]
        finding, = inspect_ground(board)
        self.assertAlmostEqual(finding.at[0], 80)
        self.assertIn("1.02 毫米", finding.detail)
        board.shapes.append(plane(55,105))
        self.assertEqual(inspect_ground(board), [])

    def test_empty_enabled_inner_layer_separates_remote_plane(self):
        board = Board([section("PCB", row("LAYER", '["LAYER",15]', layerType="SIGNAL", use=True))])
        board.shapes = [plane(0,50),plane(100,200),Shape("a","走线",1,[(10,0),(180,0)],net="CLK")]
        self.assertEqual(inspect_ground(board), [])
        self.assertTrue(any("相邻" in n for n in inspect(board)["notices"]))

    def test_arc_gap_spans_two_chords_and_does_not_count_open_ends(self):
        board = Board([section("PCB")])
        board.shapes = [plane(10,60),plane(140,190),
                        Shape("arc","圆弧",1,[(0,0),(100,5),(200,0)],net="CLK")]
        finding, = inspect_ground(board)
        self.assertAlmostEqual(finding.at[0], 100)
        self.assertAlmostEqual(finding.at[1], 5)
        self.assertIn("2.03 毫米", finding.detail)
        board.shapes.pop(0)
        self.assertEqual(inspect_ground(board), [])

    def test_transition_between_ground_domains_and_duplicate_copper(self):
        board = Board([section("PCB")])
        board.shapes = [plane(0,60),plane(0,60),plane(60,200,"AGND"),
                        Shape("a","走线",1,[(100,0),(20,0)],net="ADC")]
        crossing, = [f for f in inspect_ground(board) if f.refs == ["a"]]
        self.assertIn("AGND → GND", crossing.detail)
        self.assertAlmostEqual(crossing.at[0], 60)
