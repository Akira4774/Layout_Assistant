"""Official desktop CLI transport. No shell invocation or arbitrary remote commands."""
from __future__ import annotations

import base64
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

from .source import project_files, unpack


def call(*args: str, timeout=40, script: str | None=None, accept_failure=False):
    exe=os.environ.get("LAYOUT_HELPER_EDA") or shutil.which("lceda-pro")
    if not exe:
        raise ValueError("找不到 lceda-pro，请将嘉立创专业版 CLI 加入系统路径")
    result=subprocess.run([exe,*args],input=script,capture_output=True,encoding="utf-8",errors="replace",timeout=timeout,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    try:
        envelope=json.loads(result.stdout)
    except ValueError as exc:
        raise ValueError("嘉立创 CLI 未返回结构化结果："+(result.stderr or result.stdout)[-400:]) from exc
    if not isinstance(envelope, dict):
        raise ValueError("嘉立创 CLI 返回了未识别的结构")
    if (not accept_failure or envelope.get("ok")) and (result.returncode or not envelope.get("ok")):
        error=envelope.get("error") or {}
        raise ValueError(str(error.get("message") or error or "嘉立创 CLI 调用失败"))
    return envelope.get("value") if envelope.get("ok") else envelope


_LEGACY_FIELDS = {("CANVAS", "layerBrightness"), ("COMPONENT", "footprintPrimitives"),
                  ("PREFERENCE", "preferenceConfig")}


def _validate_cli(path: Path, *, lenient=False):
    opts = ("--lenient", "true") if lenient else ()
    value = call("format", "validate", "--file", str(path), "--max-problems", "4000", *opts,
                 accept_failure=True)
    if not isinstance(value, dict) or not isinstance(value.get("problems"), list):
        raise ValueError("官方校验未返回完整诊断")
    summary = value.get("summary", {})
    if sum(summary.get(kind, 0) for kind in ("error", "warning", "info")) != len(value["problems"]):
        raise ValueError("官方校验结果被截断，无法安全写回")
    return value


def _legacy(problem):
    return problem.get("code") == "SCHEMA_REQUIRED" and (problem.get("type"), problem.get("field")) in _LEGACY_FIELDS


def _fingerprints(value, path, severity=None):
    lines = path.read_text(encoding="utf-8-sig").split("\n")
    result = Counter()
    for issue in value["problems"]:
        if severity is not None and issue.get("severity") != severity:
            continue
        line = issue.get("fileLine")
        raw = lines[line-1] if isinstance(line, int) and 1 <= line <= len(lines) else None
        if _legacy(issue) and raw is None:
            raise ValueError("无法将旧版格式缺项对应到源记录")
        key = tuple(issue.get(k) for k in ("severity", "code", "docUuid", "type", "id", "field", "message"))
        result[key + (raw,)] += 1
    return result


def validate(path: Path, baseline: Path | None = None):
    value = _validate_cli(path)
    if value.get("ok") is True:
        if baseline is None:
            return {**value, "mode": "strict"}
        original = _validate_cli(baseline)
        if not (_fingerprints(value, path, "warning") - _fingerprints(original, baseline, "warning")):
            return {**value, "mode": "strict"}
        raise ValueError("本次变更新增了官方格式警告")
    errors = [p for p in value["problems"] if p.get("severity") == "error"]
    if baseline is not None and errors and all(_legacy(p) for p in errors):
        original = _validate_cli(baseline)
        before = _fingerprints(original, baseline, "error")
        if not (_fingerprints(value, path, "error") - before):
            original_compat = _validate_cli(baseline, lenient=True)
            draft_compat = _validate_cli(path, lenient=True)
            if (original_compat.get("ok") is True and draft_compat.get("ok") is True
                    and not (_fingerprints(draft_compat, path, "warning")
                             - _fingerprints(original_compat, baseline, "warning"))):
                return {**draft_compat, "mode": "legacy", "strictErrors": len(errors)}
    errors.sort(key=_legacy)
    detail = json.dumps((errors or value["problems"])[:3], ensure_ascii=False)[:900]
    raise ValueError("官方格式校验未通过：" + detail)


def run_in(session: str, code: str, timeout=30):
    if not str(session).strip():
        raise ValueError("请选择嘉立创会话")
    # --code-file accepts a UTF-8 file and avoids Windows command line length limits.
    with tempfile.TemporaryDirectory() as td:
        p=Path(td)/"command.js"; p.write_text(code,encoding="utf-8")
        return call("invoke","--session",str(session),"--code-file",str(p),"--timeout",str(timeout*1000),timeout=timeout+10)


def sessions():
    value=call("session","list")
    return [item for item in value if isinstance(item, dict) and item.get("status") not in ("closed", "aborted")] if isinstance(value, list) else []


def capture(session: str):
    value=run_in(session,"""
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!doc || doc.documentType !== 3) throw new Error('请先在嘉立创中切换到 PCB 标签');
const source = await eda.sys_FileManager.getDocumentSource();
if (typeof source !== 'string' || !source) throw new Error('当前画布没有返回源码');
return {uuid: doc.uuid, source};
""")
    if not isinstance(value, dict) or not isinstance(value.get("uuid"), str) or not isinstance(value.get("source"), str):
        raise ValueError("嘉立创未返回完整画布数据")
    return value


def apply_canvas(session: str, uuid: str, before: str, after: str):
    literal=lambda x:json.dumps(x,ensure_ascii=True)
    result = run_in(session,f"""
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!doc || doc.documentType !== 3 || doc.uuid !== {literal(uuid)}) throw new Error('当前 PCB 已切换，操作取消');
const source = await eda.sys_FileManager.getDocumentSource();
if (source !== {literal(before)}) throw new Error('画布在预览后已经变化，请重新读取');
if (!await eda.sys_FileManager.setDocumentSource({literal(after)})) throw new Error('编辑器未接受变更');
return {{staged:true}};
""",timeout=45)
    if not isinstance(result, dict) or result.get("staged") is not True:
        raise ValueError("未取得编辑器写入确认，请检查编辑器当前状态")
    return result


def import_archive(src: Path, destination: Path) -> Path:
    try:
        return unpack(src,destination)
    except (ValueError, zipfile.BadZipFile) as exc:
        if str(exc)!="没有找到 .epcb2 板文件" and not isinstance(exc,zipfile.BadZipFile):
            raise
    if src.stat().st_size>24*1024*1024:
        raise ValueError("官方导入桥接的归档上限为 24 兆；请在编辑器中转换为 .eprj3")
    destination.mkdir(parents=True,exist_ok=False)
    opened=call("open","--headless","true")
    session=str(opened.get("sessionId") or opened.get("id") or opened.get("session") or "")
    if not session:
        raise ValueError("未取得嘉立创临时会话")
    try:
        blob=json.dumps(base64.b64encode(src.read_bytes()).decode("ascii"))
        name=json.dumps(src.name,ensure_ascii=True); folder=json.dumps(str(destination),ensure_ascii=True)
        run_in(session,f"""
const buffer = Uint8Array.from(atob({blob}), c => c.charCodeAt(0));
const file = new File([buffer],{name},{{type:'application/zip'}});
const item = await eda.sys_FileManager.importProjectByProjectFile(file,'JLCEDA Pro',undefined,{{operation:'Offline Client Local Path',folderPath:{folder},fileFormat:'eprj3'}});
if (!item || !item.uuid) throw new Error('嘉立创未返回新工程');
return item;
""",timeout=90)
        boards=project_files(destination)
        return next(iter(sorted(destination.rglob("*.eprj3"))),boards[0])
    finally:
        try:
            call("session","close","--session",session,"--destroy","true")
        except (OSError,ValueError,subprocess.TimeoutExpired):
            pass
