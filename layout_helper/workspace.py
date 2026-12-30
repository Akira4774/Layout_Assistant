"""Single-user workbench state; previews never modify the source."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
import time

from .board import Board
from .changes import backup, commit, digest, plan
from . import eda, report
from .review import inspect
from .source import decode_bytes, project_files, schematics


@dataclass
class Document:
    raw: bytes
    board: Board
    indices: list[str]
    schematic: list

    @classmethod
    def read(cls, raw: bytes, schematic: list, index: int, path: Path | None = None):
        sections=decode_bytes(raw, path)
        boards=[next((r.data.get("title") for r in s.rows if r.kind=="META"),None) or f"板卡 {i+1}"
                for i,s in enumerate(s for s in sections if s.family=="PCB")]
        if index < 0 or index >= len(boards):
            raise ValueError("文件不包含所选 PCB 文档")
        return cls(raw,Board(sections,schematic,index),boards,schematic)


class Workspace:
    def __init__(self, home: Path):
        self.home=home
        self.path: Path | None=None
        self.files: list[Path]=[]
        self.index=0
        self.doc: Document | None=None
        self.canvas: tuple[str,str] | None=None
        self.pending=None
        self.previous=None
        self.cached=None
        self.archive=None
        self.read_only=False

    def select(self, raw_path: str, file_index=0, doc_index=0):
        if not raw_path.strip():
            raise ValueError("请输入工程路径")
        path=Path(raw_path.strip().strip('"')).expanduser().resolve()
        if path.is_file() and path.suffix.lower()==".epro2":
            original=path
            if self.archive and self.archive[0]==original and self.archive[1].exists():
                path=self.archive[1]
            else:
                path=eda.import_archive(original,self.home/"imports"/f"{original.stem}-{time.time_ns()}")
                self.archive=(original,path)
        files=project_files(path)
        if file_index<0 or file_index>=len(files):
            raise ValueError("板文件序号无效")
        item=files[file_index]
        doc=Document.read(item.read_bytes(),schematics(item),doc_index,item)
        self.path=item; self.files=files; self.index=doc_index; self.doc=doc
        self.canvas=self.pending=self.previous=self.cached=None
        self.read_only=False
        return self.state()

    def demo(self):
        path = Path(__file__).with_name("web") / "demo.epcb2"
        self.select(str(path))
        self.read_only = True
        self.files = []
        return self.state()

    def attach(self, identifier: str):
        value=eda.capture(identifier)
        doc=Document.read(value['source'].encode('utf-8'),[],0)
        self.path=None; self.files=[]; self.index=0; self.doc=doc
        self.canvas=(identifier,value['uuid']); self.pending=self.previous=self.cached=None
        self.read_only=os.environ.get("LAYOUT_HELPER_CANVAS_WRITE") != "1"
        return self.state()

    def require(self):
        if not self.doc:
            raise ValueError("请先打开本地板卡或读取当前画布")
        return self.doc

    def audit(self, options=None):
        options=options or {}
        params={"decouple_mm":float(options.get("decouple_mm",5)),"pair_mm":float(options.get("pair_mm",2)),"angle":float(options.get("angle",91))}
        if not (0<params['decouple_mm']<=100 and 0<params['pair_mm']<=100 and 1<params['angle']<=179):
            raise ValueError("检查阈值超出范围")
        if not self.cached or self.cached[0]!=params:
            self.cached=(params,inspect(self.require().board,**params))
        return self.cached[1]

    def snapshots(self):
        if not self.path or self.read_only:
            return []
        folder=self.path.parent/".layout-helper"/self.path.name
        return sorted((p.name for p in folder.glob("*.epcb2") if p.is_file()),reverse=True)

    def state(self):
        doc=self.require()
        return dict(board=doc.board.view(),path="嘉立创当前画布" if self.canvas else "内置演示 · 只读" if self.read_only else str(self.path),files=[str(p) for p in self.files],
                    documents=doc.indices,index=self.index,snapshots=self.snapshots(),canvas=bool(self.canvas),readOnly=self.read_only)

    def preview(self, action: str):
        doc=self.require()
        changes=plan(doc.board,action)
        meta=changes.manifest()
        if changes.replacements or changes.additions:
            text=changes.result(original=doc.raw)
            result=Document.read(text.encode(),doc.schematic,self.index)
            self.pending=(digest(doc.raw),text,result)
            return dict(**meta,after=result.board.view())
        self.pending=None
        return dict(**meta,after=None)

    def apply(self):
        doc=self.require()
        if self.read_only:
            if self.canvas:
                raise ValueError("画布写回尚未验收；请使用本地工程副本写回")
            raise ValueError("内置演示板仅供预演；请复制演示文件后再写回")
        if not self.pending:
            raise ValueError("没有已预演的变更")
        expected,text,result=self.pending
        if self.path:
            snap=commit(self.path,expected,text,eda.validate)
        elif self.canvas:
            with tempfile.TemporaryDirectory() as td:
                draft=Path(td)/"canvas.epcb2"; draft.write_bytes(text.encode())
                baseline=Path(td)/"before.epcb2"; baseline.write_bytes(doc.raw)
                eda.validate(draft,baseline)
            folder=self.home/"canvas"
            snap=backup(folder/f"{self.canvas[1] if self.canvas[1].isalnum() else 'canvas'}.epcb2",doc.raw)
            eda.apply_canvas(*self.canvas,doc.raw.decode('utf-8'),text)
        else:
            raise ValueError("没有可写的工程来源")
        self.previous=doc; self.doc=result; self.pending=self.cached=None
        return dict(**self.state(),backup=str(snap))

    def snapshot(self, name: str, restore=False):
        doc=self.require()
        if not self.path or name not in self.snapshots():
            raise ValueError("找不到所选快照")
        item=self.path.parent/".layout-helper"/self.path.name/name
        previous=Document.read(item.read_bytes(),doc.schematic,self.index,item)
        if restore:
            backup_path=commit(self.path,digest(doc.raw),previous.raw,eda.validate)
            self.doc=Document.read(self.path.read_bytes(),doc.schematic,self.index); self.previous=doc; self.cached=self.pending=None
            return dict(**self.state(),backup=str(backup_path))
        self.previous=previous
        self.pending=None
        return previous.board.view()

    def export(self, filename: str, compare=False):
        doc=self.require(); p=Path(filename).expanduser().absolute()
        if p.suffix.lower() not in (".svg",".html"):
            raise ValueError("报告扩展名须为 .html 或 .svg")
        if p.is_symlink():
            raise ValueError("不能写入符号链接")
        if compare and p.suffix.lower() != ".html":
            raise ValueError("前后对比请导出为 HTML")
        if compare and not self.previous and not self.pending:
            raise ValueError("请先预演调整或选取快照，再导出对照")
        params = self.cached[0] if self.cached else {}
        if compare and self.pending:
            newer = self.pending[2].board
            return str(report.export(newer, inspect(newer, **params), p, (doc.board, self.audit(params))))
        earlier=(self.previous.board,inspect(self.previous.board,**params)) if compare else None
        return str(report.export(doc.board,self.audit(self.cached[0] if self.cached else None),p,earlier))

    def validate(self):
        doc=self.require()
        if self.path:
            return eda.validate(self.path)
        with tempfile.TemporaryDirectory() as td:
            draft=Path(td)/"canvas.epcb2"; draft.write_bytes(doc.raw); return eda.validate(draft)
