from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from layout_helper.board import Shape
from layout_helper.review import pad_on_route, module_return_paths
from layout_helper.workspace import Workspace
from layout_helper.source import Row, decode

DEMO = Path(__file__).resolve().parents[1] / "layout_helper" / "web" / "demo.epcb2"


def row(kind, record_id, **data):
    return Row(dict(type=kind,id=record_id,ticket=1),data)


def line(key, a, b, net, layer=1):
    return row("LINE",key,layerId=layer,netName=net,width=9,startX=a[0],startY=a[1],endX=b[0],endY=b[1])


def terminal(ref, x, connections, *, positions=(0, 80), y=120):
    library = [row("DOCHEAD","",docType="FOOTPRINT",uuid=f"fixture-foot-{ref}")]
    for i,dy in enumerate(positions,1):
        library.append(row("PAD",f"pad-{i}",layerId=1,num=str(i),centerX=0,centerY=dy,
                           defaultPad=dict(width=20,height=20),hole=dict(width=0,height=0)))
    component = row("COMPONENT",f"instance-{ref}",x=x,y=y,layerId=1,
                    attrs=dict(Designator=ref,Footprint=f"fixture-foot-{ref}"))
    nets = [row("PAD_NET",f'["PAD_NET","instance-{ref}","{i}","pad-{i}"]',padNet=net)
            for i,net in enumerate(connections,1)]
    return [component,*nets],library


class EquivalenceTests(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.workspace=Workspace(self.root/"home")
        self.file=self.root/"fixture.epcb2"

    def open_board(self, records, *library, demo=False):
        board=DEMO.read_text(encoding="utf-8") if demo else "\n".join(
            r.encode() for r in [row("DOCHEAD","",docType="PCB",uuid="fixture"),
                row("POLY","board-outline",layerId=11,path=["R",0,800,1200,800,0,50])])
        tail="\n".join(r.encode() if isinstance(r,Row) else r for r in [*records,*library])
        self.file.write_text(board.rstrip()+"\n"+tail+"\n",encoding="utf-8")
        self.workspace.select(str(self.file))

    def test_deleted_pour_does_not_hide_otherwise_safe_chamfer(self):
        deleted='{"type":"POUR","id":"stale","ticket":183}|||'
        copper=row("POURED",'["POURED","stale"]',pourFill=[dict(fill=True,path=[0,0,"L",10,0,10,10,0,10])])
        self.open_board([deleted,copper],demo=True)
        before=self.file.read_bytes()
        self.assertEqual(self.workspace.preview("chamfer")["created"],1)
        self.assertEqual(self.file.read_bytes(),before)
        self.open_board([copper],demo=True)
        self.assertEqual(self.workspace.preview("chamfer")["created"],0)
        self.assertTrue(self.workspace.state()["board"]["unreadable"])

    def test_branched_corner_is_reported_but_kept(self):
        self.open_board([line("branch",(420,210),(480,270),"SENSE")],demo=True)
        corners=[f for f in self.workspace.audit()["findings"] if f["module"]=="corner"]
        self.assertEqual(len(corners),1)
        self.assertIn("多分支",corners[0]["title"])
        self.assertEqual(self.workspace.preview("chamfer")["created"],0)

    def test_differential_measurement_excludes_duplicate_connector_pin_tap(self):
        pos,neg="USB_D+","USB_D-"
        src,src_lib=terminal("J12",150,(pos,neg,pos),positions=(0,80,160))
        dst,dst_lib=terminal("U9",450,(pos,neg))
        self.open_board([*src,*dst,line("p",(150,120),(450,120),pos),line("n",(150,200),(450,200),neg),
                         line("tap",(150,120),(150,280),pos)],*src_lib,*dst_lib)
        pair,=self.workspace.audit()["pairs"]
        self.assertEqual(pair["measurement"],"主路径")
        self.assertEqual((pair["plus_mm"],pair["minus_mm"],pair["plus_stub_mm"]),(7.62,7.62,4.064))
        self.assertTrue(pair["length_ok"])
        self.assertTrue(pair["coupling"]["needs_review"])
        self.assertEqual(pair["coupling"]["uncoupled_mm"],7.62)

    def test_ground_via_plan_uses_neighbor_to_clear_redundant_candidate(self):
        c1,c1_lib=terminal("C41",300,("GND","3V3"),y=400)
        c2,c2_lib=terminal("C42",380,("GND","3V3"),y=400)
        self.open_board([*c1,*c2,row("POUR","bottom-plane",netName="GND",layerId=2,path=[100,100,"L",1100,100,1100,700,100,700]),
                         row("POURED",'["POURED","bottom-plane"]',pourFill=[dict(fill=True,path=[10,10,"L",110,10,110,70,10,70])])],
                        *c1_lib,*c2_lib)
        self.assertEqual(sum(f["title"]=="去耦地端过孔偏远" for f in self.workspace.audit()["findings"]),2)
        draft=self.workspace.preview("vias")
        self.assertEqual(draft["created"],2)  # One via and its fanout.
        self.assertEqual([(v["ref"],v["pin"]) for v in draft["targets"]],[("C41","1")])
        self.assertIn("重建铺铜",draft["notes"][-1])
        new_file=self.root/"preview.epcb2"
        new_file.write_text(self.workspace.pending[1],encoding="utf-8")
        self.workspace.select(str(new_file))
        self.assertEqual(self.workspace.preview("vias")["created"],0)

    def test_decoupling_detects_ic_before_capacitors_on_supply_path(self):
        plug,plug_lib=terminal("USB8",150,("VBUS",),positions=(0,),y=400)
        load,load_lib=terminal("U13",210,("VBUS",),positions=(0,),y=400)
        c1,c1_lib=terminal("C41",275,("VBUS","GND"),y=400)
        c2,c2_lib=terminal("C42",340,("VBUS","GND"),y=400)
        segments=[line(str(i),(a,400),(b,400),"VBUS") for i,(a,b) in enumerate([(150,210),(210,275),(275,340)])]
        self.open_board([*plug,*load,*c1,*c2,*segments],*plug_lib,*load_lib,*c1_lib,*c2_lib)
        findings = self.workspace.audit()["findings"]
        self.assertIn("U13.1 → C41 · VBUS", [f["detail"] for f in findings if f["title"]=="供电先经过芯片引脚再到去耦电容"])
        self.assertIn("VBUS · C41 → C42", [f["detail"] for f in findings if f["title"]=="多个去耦电容共用串接路径"])

    def test_power_path_accounts_for_copper_width_on_same_layer(self):
        pad = Shape("load", "焊盘", 1, [(50,3),(60,3),(60,13),(50,13)])
        self.assertTrue(pad_on_route(pad, ([(1,(20,0),(80,0),8)],set())))
        self.assertFalse(pad_on_route(pad, ([(1,(20,0),(80,0),4)],set())))
        self.assertFalse(pad_on_route(pad, ([(2,(20,0),(80,0),8)],set())))

    def test_regulator_return_gap_uses_component_and_adjacent_layers(self):
        reg,reg_lib=terminal("U21",250,("VBUS","GND","+3V3"),positions=(0,80,160),y=320)
        out,out_lib=terminal("C31",480,("+3V3","GND"),y=320)
        self.open_board([*reg,*out],*reg_lib,*out_lib)
        board=self.workspace.doc.board
        part=next(part for part in board.parts.values() if part.ref=="U21")
        part.pins={"1":"IN","2":"GND","3":"OUT"}
        def coverage(point, layers):
            # Remote copper cannot bridge a gap in the local return corridor.
            covered = (2 in layers and not 300 <= point[0] <= 380) or 16 in layers
            return {"GND"} if covered else set()
        items=list(module_return_paths(board,coverage,lambda layer:(2,)))
        self.assertEqual([f.title for f in items],["电源滤波电容地孔偏远","电源输出回流疑似被分割"])
        bridged=list(module_return_paths(board,coverage,lambda layer:(2,16)))
        self.assertEqual([f.title for f in bridged],["电源滤波电容地孔偏远"])

    def test_labels_use_framed_schematic_and_skip_existing_text(self):
        cn,cn_lib=terminal("CN8",400,("$8N42","GND"),y=400)
        self.open_board(cn,*cn_lib)
        self.assertEqual([v["label"] for v in self.workspace.preview("labels")["targets"]],["GND"])
        sch=self.root/"sch";sch.mkdir()
        content=[row("DOCHEAD","",docType="SCH_PAGE",uuid="fixture-sch"),
                 row("RECT","frame",dotX1=0,dotX2=500,dotY1=400,dotY2=0),
                 row("TEXT","title",x=100,y=0,value="电压采集电路"),
                 row("COMPONENT","symbol",x=150,y=250),
                 row("ATTR","ref",parentId="symbol",key="Designator",value="CN8")]
        (sch/"page.esch2").write_text("\n".join(r.encode() for r in content),encoding="utf-8")
        self.workspace.select(str(self.file))
        results=self.workspace.preview("labels")
        self.assertEqual([(v["pin"],v["label"]) for v in results["targets"]],[("1","VIN"),("2","GND")])
        result=self.root/"annotated.epcb2"
        result.write_text(self.workspace.pending[1],encoding="utf-8")
        self.workspace.select(str(result))
        self.assertEqual(self.workspace.preview("labels")["created"],0)

    def test_rounded_board_keeps_real_edges_and_cuts_only_corners(self):
        self.open_board([])
        board=self.workspace.doc.board
        self.assertTrue(all(board.on_board(p) for p in [(5,400),(600,5),(1195,400),(600,795)]))
        self.assertFalse(any(board.on_board(p) for p in [(2,2),(1198,2),(1198,798),(2,798)]))

    def test_silk_only_moves_designators_when_present(self):
        cn,cn_lib=terminal("CN8",400,("3V3","GND"),y=400)
        ref=row("ATTR","shown-ref",parentId="instance-CN8",layerId=3,key="Designator",valueVisible=True,
                value="CN8",x=400,y=400,fontSize=40,strokeWidth=4,origin="LEFT_BOTTOM",angle=90)
        text=row("STRING","fixed-caption",layerId=3,text="ANALOG",x=400,y=400,fontSize=40,angle=90)
        self.open_board([*cn,ref,text],*cn_lib)
        before=self.workspace.audit()["designators"]
        self.assertEqual(before["visible"],1)
        self.assertGreater(before["conflicts"],0)
        self.assertEqual(self.workspace.preview("silk")["updated"],1)
        draft=decode(self.workspace.pending[1])[0]
        rows={r.key:r for r in draft.rows}
        self.assertEqual(rows["fixed-caption"].data,text.data)
        self.assertEqual(rows["shown-ref"].data["angle"],0)
