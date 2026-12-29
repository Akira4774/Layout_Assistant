"""Loopback-only browser workbench with per-process authorization."""
from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
from urllib.parse import urlsplit
import webbrowser

from . import advice, eda
from .workspace import Workspace

WEB=Path(__file__).with_name("web")
ASSETS={"/":("index.html","text/html"),"/workbench.css":("workbench.css","text/css"),"/workbench.js":("workbench.js","text/javascript")}


def pick(mode: str):
    import tkinter as tk
    from tkinter import filedialog
    root=tk.Tk(); root.withdraw(); root.attributes("-topmost",True)
    try:
        if mode=="folder": return filedialog.askdirectory(title="选择工程目录",parent=root)
        if mode=="html": return filedialog.asksaveasfilename(title="保存诊断报告",defaultextension=".html",filetypes=[("诊断报告","*.html"),("板图","*.svg")],parent=root)
        return filedialog.askopenfilename(title="打开嘉立创工程",filetypes=[("嘉立创工程","*.eprj3 *.epcb2 *.epro2"),("所有文件","*.*")],parent=root)
    finally:
        root.destroy()


class Workbench(ThreadingHTTPServer):
    daemon_threads=True

    def __init__(self, port: int, home: Path):
        self.token=secrets.token_urlsafe(32)
        self.state=Workspace(home)
        self.guard=threading.Lock()
        super().__init__(("127.0.0.1",port),Handler)
        self.origin=f"http://127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):
        pass

    def reply(self,code, data: bytes, media: str):
        self.send_response(code)
        self.send_header("Content-Type",media+"; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get("Host")==f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        item=ASSETS.get(urlsplit(self.path).path)
        if not item or not self.valid_host():
            return self.reply(404,b"Not found","text/plain")
        self.reply(200,(WEB/item[0]).read_bytes(),item[1])

    def do_POST(self):
        request=urlsplit(self.path).path
        if request!="/command" or not self.valid_host() or self.headers.get("Origin") not in (None,self.server.origin) or not secrets.compare_digest(self.headers.get("X-Workbench-Token", "").encode("utf-8"), self.server.token.encode("ascii")):
            return self.send_error(HTTPStatus.FORBIDDEN)
        if self.headers.get_content_type()!="application/json":
            return self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=256_000:
                raise ValueError("请求体太大或为空")
            body=json.loads(self.rfile.read(n)); command=body["command"]
            with self.server.guard:
                data=self.execute(command,body)
            encoded=json.dumps({"data":data},ensure_ascii=False,allow_nan=False,separators=(",",":")).encode()
            status=200
        except Exception as exc:
            status=400
            encoded=json.dumps({"error":str(exc) or "操作失败"},ensure_ascii=False).encode()
        self.reply(status,encoded,"application/json")

    def execute(self, c, a):
        w=self.server.state
        if c=="choose": return pick(a.get("mode","file"))
        if c=="demo": return w.demo()
        if c=="open": return w.select(a['path'],int(a.get('file',0)),int(a.get('document',0)))
        if c=="audit": return w.audit(a.get("options"))
        if c=="preview": return w.preview(a['action'])
        if c=="apply": return w.apply()
        if c=="snapshot": return w.snapshot(a['name'],bool(a.get('restore')))
        if c=="validate": return w.validate()
        if c=="export": return w.export(a['filename'],bool(a.get('compare')))
        if c=="doctor": return eda.call("doctor")
        if c=="sessions": return eda.sessions()
        if c=="attach": return w.attach(str(a['session']))
        if c=="profiles": return advice.PROFILES
        if c=="advise":
            issues=w.audit(w.cached[0] if w.cached else None)
            if not a.get("endpoint"): return advice.rules(issues,str(a.get('prompt','')))
            if a.get("consent") is not True: raise ValueError("请先同意发送检查摘要")
            return advice.remote(issues,str(a.get('prompt','')),endpoint=a['endpoint'],model=a['model'],key=a.get('key',''))
        raise ValueError("未识别的工作台操作")


def serve(port: int, home: Path, quiet=False):
    with Workbench(port,home) as app:
        url=app.origin+"/#"+app.token
        print(f"Layout 助手：{url}",flush=True)
        if not quiet:
            webbrowser.open(url)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass
