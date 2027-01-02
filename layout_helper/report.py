"""Export a self-contained annotated SVG or HTML report."""
from __future__ import annotations

from html import escape
from pathlib import Path
from xml.sax.saxutils import quoteattr

from .board import Board
from .review import LABELS


def svg(board: Board, findings: dict) -> str:
    b=board.bounds.inflate(25)
    layers={1:"#0f796d",2:"#653c97",3:"#845719",4:"#704989",11:"#374b55"}
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{b.left:.2f} {-b.top:.2f} {b.right-b.left:.2f} {b.top-b.bottom:.2f}" role="img">',
         '<title>板图及检查标记</title>',f'<rect x="{b.left}" y="{-b.top}" width="{b.right-b.left}" height="{b.top-b.bottom}" fill="#f2f5f4"/>']
    def pts(points): return " ".join(f"{x:.3f},{-y:.3f}" for x,y in points)
    order={"覆铜":0,"板框":1,"走线":2,"圆弧":2,"焊盘":3,"过孔":4,"文本":5}
    for s in sorted(board.shapes,key=lambda s:order.get(s.kind,2)):
        if s.kind in ("禁区","铺铜边界"):
            continue
        c=layers.get(s.layer,"#566e94"); x,y=s.points[0]
        if s.kind=="过孔":
            out.append(f'<circle cx="{x}" cy="{-y}" r="{s.width/2}" fill="{c}"/>')
        elif s.kind=="文本":
            out.append(f'<text x="{x}" y="{-y}" fill="{c}" font-size="{s.width}" transform="rotate({-s.angle} {x} {-y})">{escape(s.name)}</text>')
        elif s.kind in ("焊盘","覆铜","图形"):
            path=" ".join(f"M {pts(r)} Z" for r in s.rings or [s.points])
            out.append(f'<path d={quoteattr(path)} fill="{c}" fill-rule="evenodd" opacity="{.19 if s.kind=="覆铜" else .75}"/>')
        else:
            for ring in (s.rings or [s.points]):
                tag="polygon" if s.kind=="板框" and s.rings else "polyline"
                out.append(f'<{tag} points={quoteattr(pts(ring))} stroke="{c}" fill="none" stroke-width="{max(s.width,1)}"/>')
    for i,f in enumerate(findings['findings'],1):
        x,y=f['at']; out.append(f'<circle cx="{x}" cy="{-y}" r="15" fill="#fff6ef" stroke="#af3427" stroke-width="3"><title>{escape(str(i)+". "+f["title"]+" · "+f["detail"])}</title></circle>')
    return "\n".join([*out,"</svg>"])


def component_table(issues: dict) -> str:
    rows = []
    for part in issues.get("components", []):
        if part["role"] == "其他":
            continue
        inputs = []
        for pin in part["power_inputs"]:
            count = len(pin["pads"])
            pads = f"（{count} 个焊盘）" if count > 1 else ""
            name = "按网名推断" if pin["inferred"] else pin["name"]
            inputs.append(f"{pin['pin'] or '?'} {name} → {pin['net']}{pads}")
        role = " · ".join(filter(None, (part["role"],part["regulator"])))
        cells = (part["ref"], part["schematic_ref"], role, part["name"], "；".join(inputs))
        rows.append("<tr>" + "".join(f"<td>{escape(text)}</td>" for text in cells) + "</tr>")
    if not rows:
        return ""
    return ("<h2>器件识别与供电脚</h2><table><thead><tr><th>PCB 位号</th><th>原理图位号</th>"
            "<th>推断类型</th><th>器件</th><th>供电脚与网络</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table>")


def export(board: Board, issues: dict, target: Path, earlier: tuple[Board,dict] | None=None) -> Path:
    svg_text=svg(board,issues)
    if target.suffix.lower()==".svg":
        if earlier:
            raise ValueError("前后对比请导出为 HTML")
        text=svg_text
    else:
        counts="".join(f"<li>{LABELS[k]}：{n} 项"+(f"（原 {earlier[1]['counts'][k]} 项）" if earlier else "")+"</li>" for k,n in issues['counts'].items())
        detail="".join(f"<tr><td>{i}</td><td>{LABELS[f['module']]}</td><td>{escape(f['title'])}</td><td>{escape(f['detail'])}</td></tr>" for i,f in enumerate(issues['findings'],1))
        notices="".join(f"<li>{escape(n)}</li>" for n in issues.get("notices",[]))
        previous=f"<section><h2>变更前</h2>{svg(*earlier)}</section>" if earlier else ""
        text=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Layout 助手 · 板卡诊断</title>
<style>body{{font:16px system-ui;margin:32px auto;max-width:1200px;padding:0 20px;color:#163737;background:#f8f7f2}}svg{{width:100%;max-height:65vh}}table{{border-collapse:collapse;width:100%}}td,th{{padding:10px;text-align:left;border-bottom:1px solid #bccac9}}.maps{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}}</style>
<h1>{escape(board.title)} · 板卡诊断</h1><p>Layout 助手 · 胡太志 | 单位：毫米。此报告不是制造校验结论。</p><ul>{counts}{notices}</ul>
<div class="maps">{previous}<section><h2>{'变更后' if earlier else '板图'}</h2>{svg_text}</section></div>
<h2>复核清单</h2><table><thead><tr><th>编号</th><th>检查项</th><th>结论</th><th>证据</th></tr></thead><tbody>{detail}</tbody></table>
{component_table(issues)}</html>'''
    target.write_text(text,encoding="utf-8",newline="\n")
    return target
