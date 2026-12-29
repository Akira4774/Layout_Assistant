"""命令行与浏览器入口。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import advice, eda
from .changes import ACTIONS
from .server import serve
from .workspace import Workspace

HOME=Path.home()/".layout-helper"


def main(argv=None):
    p=argparse.ArgumentParser(description="Layout 助手 · 胡太志 | 嘉立创 PCB 检查工作台")
    cmd=p.add_subparsers(dest="command")
    web=cmd.add_parser("web",help="启动本机工作台"); web.add_argument("--port",type=int,default=0); web.add_argument("--no-browser",action="store_true")
    cmd.add_parser("doctor",help="检查嘉立创 CLI 连接")
    group={k:cmd.add_parser(k,help=v) for k,v in {"audit":"运行板卡检查","edit":"生成或提交变更","validate":"官方格式校验","report":"导出诊断报告","models":"运行模型兼容性横评","import":"导入归档"}.items()}
    for sub in group.values():
        sub.add_argument("project",type=Path); sub.add_argument("--file",type=int,default=0); sub.add_argument("--board",type=int,default=0)
    for key in ("audit","report","models"):
        group[key].add_argument("--decouple-mm",type=float,default=5); group[key].add_argument("--pair-mm",type=float,default=2); group[key].add_argument("--angle",type=float,default=91)
    group['edit'].add_argument("action",choices=ACTIONS); group['edit'].add_argument("--apply",action="store_true",help="官方验证通过后写回；默认只预演")
    group['report'].add_argument("output",type=Path); group['report'].add_argument("--snapshot")
    group['models'].add_argument("profiles",type=Path); group['models'].add_argument("--send-summary",action="store_true",help="允许发送检查摘要")
    a=p.parse_args(argv)
    try:
        if a.command in (None,"web"):
            serve(getattr(a,"port",0),HOME,getattr(a,"no_browser",False)); return 0
        if a.command=="doctor":
            data=eda.call("doctor")
        else:
            w=Workspace(HOME); state=w.select(str(a.project),a.file,a.board)
            options={k:getattr(a,k) for k in ("decouple_mm","pair_mm","angle") if hasattr(a,k)}
            if a.command=="audit": data=w.audit(options)
            elif a.command=="edit":
                data=w.preview(a.action); data.pop("after",None)
                if a.apply and (data['created'] or data['updated']): data['backup']=w.apply()['backup']
            elif a.command=="validate": data=w.validate()
            elif a.command=="report":
                w.audit(options)
                if a.snapshot: w.snapshot(a.snapshot)
                data={"报告":w.export(str(a.output),bool(a.snapshot))}
            elif a.command=="import": data={"已打开":state["path"],"板文件":state["files"]}
            else:
                profiles=json.loads(a.profiles.read_text(encoding="utf-8-sig"))
                if not a.send_summary and any(entry.get("name")!="规则引擎" for entry in profiles): raise ValueError("联网横评需要 --send-summary")
                data=advice.benchmark(profiles,w.audit(options))
        print(json.dumps(data,ensure_ascii=False,indent=2)); return 0
    except Exception as exc:
        print(f"操作失败：{exc}",file=sys.stderr); return 1


if __name__=="__main__":
    raise SystemExit(main())
