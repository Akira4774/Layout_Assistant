"""JLCEDA record streams, folder projects and archive intake."""
from __future__ import annotations

from codecs import BOM_UTF8
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import zipfile


@dataclass(frozen=True)
class Row:
    header: dict
    data: dict
    raw: str = ""

    @property
    def kind(self) -> str:
        return self.header["type"]

    @property
    def key(self) -> str:
        return str(self.header.get("id", ""))

    def keys(self) -> list:
        if self.key.startswith("["):
            value = json.loads(self.key)
            if isinstance(value, list):
                return value
        return []

    def encode(self) -> str:
        if self.raw:
            return self.raw
        def dump(obj):
            return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return dump(self.header) + "||" + dump(self.data) + "|"


@dataclass
class Section:
    head: Row
    rows: list[Row]

    @property
    def family(self) -> str:
        return self.head.data.get("docType", "")

    @property
    def uuid(self) -> str:
        return self.head.data.get("uuid", "")

    def attributes(self) -> dict[str, dict[str, str]]:
        result: dict[str, dict[str, str]] = {}
        for row in self.rows:
            if row.kind == "ATTR" and row.data.get("key"):
                result.setdefault(str(row.data.get("parentId", "")), {})[row.data["key"]] = str(row.data.get("value") or "")
        return result


def decode(text: str) -> list[Section]:
    sections: list[Section] = []
    decoder = json.JSONDecoder()
    lines = text.lstrip("\ufeff").rstrip(" \t\r\n").split("\n")
    for number, line in enumerate(lines, 1):
        line = line.rstrip("\r")  # Also tolerate CRCRLF from Windows text-mode copies.
        if not line.strip():
            continue
        try:
            header, boundary = decoder.raw_decode(line)
            tail = line[boundary:]
            if not isinstance(header, dict) or not isinstance(header.get("type"), str) or not tail.startswith("||"):
                raise ValueError()
            if tail == "|||":
                data = None  # Explicit deletion, not a truncated payload.
            elif tail.endswith("|"):
                data = json.loads(tail[2:-1])
            else:
                # Some exports omit only the final separator. Normalize it in
                # the draft so the record stays valid when edits append rows.
                if number != len(lines):
                    raise ValueError()
                data = json.loads(tail[2:])
                if not isinstance(data, dict):
                    raise ValueError()
                line += "|"
            row = Row(header, data if isinstance(data, dict) else {}, line)
            if row.kind == "DOCHEAD":
                sections.append(Section(row, []))
            elif sections:
                sections[-1].rows.append(row)
            else:
                raise ValueError()
        except ValueError as exc:
            raise ValueError(f"第 {number} 行不是有效的工程记录") from exc
    return sections


def decode_bytes(raw: bytes, path: Path | None = None) -> list[Section]:
    try:
        return decode(raw.decode("utf-8-sig"))
    except ValueError as exc:
        if path is None:
            raise
        raise ValueError(f"{path}：{exc}") from exc


def encode(sections: list[Section], *, original: bytes = b"") -> str:
    first_lf = original.find(b"\n")
    newline = "\r\n" if first_lf > 0 and original[first_lf - 1:first_lf] == b"\r" else "\n"
    prefix = "\ufeff" if original.startswith(BOM_UTF8) else ""
    records = (row.encode() for section in sections for row in (section.head, *section.rows))
    text = newline.join(records)
    if not text:
        return ""
    # CLI 4.1.126 accepts a bare final object or a separator followed by
    # a newline, but treats a lone trailing separator as part of the JSON.
    if original.endswith(b"}") and text.endswith("}|"):
        return prefix + text[:-1]
    return prefix + text + newline


def project_files(path: Path) -> list[Path]:
    path = path.resolve()
    if path.is_file() and path.suffix.lower() == ".epcb2":
        return [path]
    base = path.parent if path.is_file() and path.suffix.lower() == ".eprj3" else path
    if not base.is_dir():
        raise ValueError("请选择 .eprj3 工程、工程目录或 .epcb2 板文件")
    candidates = sorted(base.rglob("*.epcb2"))
    found = [p for p in candidates if p.is_file() and p.resolve().is_relative_to(base) and not any(q.startswith(".") for q in p.relative_to(base).parts)]
    if not found:
        raise ValueError("没有找到 .epcb2 板文件")
    return found


def schematics(board: Path) -> list[Section]:
    for parent in (board.parent, board.parent.parent):
        sch = parent / "sch"
        if sch.is_dir():
            return [s for f in sorted(sch.rglob("*.esch2")) for s in decode_bytes(f.read_bytes(), f)]
    return []


def unpack(archive: Path, destination: Path) -> Path:
    """Extract only safe ZIP member paths; never overwrite an existing destination."""
    with zipfile.ZipFile(archive) as bundle:
        items = bundle.infolist()
        if sum(i.file_size for i in items) > 512 * 1024 * 1024 or len(items) > 15000:
            raise ValueError("归档超过导入上限")
        destination.mkdir(parents=True, exist_ok=False)
        try:
            base = destination.resolve()
            for item in items:
                inner = PurePosixPath(item.filename.replace("\\", "/"))
                if inner.is_absolute() or not inner.parts or any(p in ("..", ".") or ":" in p or p.rstrip(" .") != p for p in inner.parts) or stat.S_ISLNK(item.external_attr >> 16):
                    raise ValueError("归档包含不安全的路径")
                target = base.joinpath(*inner.parts)
                if not target.resolve().is_relative_to(base) or (os.path.isreserved(target) if hasattr(os.path,"isreserved") else target.is_reserved()):
                    raise ValueError("归档包含不安全的路径")
                if item.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(item) as src, target.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
            first = project_files(base)[0]
            for parent in first.parents:
                if parent == base.parent:
                    break
                projects = sorted(parent.glob("*.eprj3"))
                if projects:
                    return projects[0]
            return base
        except Exception:
            shutil.rmtree(base)
            raise
