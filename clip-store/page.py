"""Writes "Search my clips.html": the clip store as one offline page. python3 page.py"""
import json, os, sqlite3
D = os.path.dirname(os.path.abspath(__file__))
html = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Search my clips</title>
<style>:root{color-scheme:light dark}body{font:16px/1.5 system-ui,sans-serif;max-width:900px;margin:0 auto;padding:24px 16px}h1{font-size:24px;margin:0 0 4px}
label{display:block;margin:16px 0 4px}input,select{font:inherit;padding:10px;width:100%;box-sizing:border-box}ul{list-style:none;padding:0}li{padding:12px 0;border-bottom:1px solid #8885}
.t{font-variant-numeric:tabular-nums;font-weight:600;margin-right:8px}.m{opacity:.75;font-size:14px;overflow-wrap:anywhere}</style>
<h1>Search my clips</h1><div id="n" class="m"></div><label for="q">Words spoken, or a clip title</label><input id="q" autofocus placeholder="blood slides"><label for="s">Show</label><select id="s"><option value="">All</option><option value="dexter">Dexter</option><option value="avatar|wholeshow">Avatar and SpongeBob</option><option value="loredrop">Invincible</option><option value="arcrecap">Jujutsu Kaisen</option></select>
<p id="r" class="m" role="status"></p><ul id="o"></ul><script>const D=__DATA__;const $=i=>document.getElementById(i),f=t=>(t>=3600?Math.floor(t/3600)+":"+String(Math.floor(t%3600/60)).padStart(2,"0"):Math.floor(t/60))+":"+String(Math.floor(t%60)).padStart(2,"0");
$("n").textContent=D.c.length+" clips, "+D.l.length.toLocaleString()+" spoken lines from "+D.c.filter(c=>c[3]).length+" of them";
function row(h,t,m){const li=document.createElement("li"),b=document.createElement("span"),d=document.createElement("div");b.className="t";b.textContent=h;d.className="m";d.textContent=m;li.append(b,t,d);return li}
function go(){const w=$("q").value.toLowerCase().split(/\\s+/).filter(Boolean),s=$("s").value,o=$("o");o.textContent="";if(!w.length){$("r").textContent="Type something to search.";return}
const ok=x=>{x=x.toLowerCase();return w.every(k=>x.includes(k))},inS=c=>!s||s.split("|").some(k=>c[2].includes(k));const a=D.c.filter(c=>inS(c)&&ok(c[0]||"")),l=D.l.filter(x=>inS(D.c[x[0]])&&ok(x[2]));
$("r").textContent=l.length+" lines and "+a.length+" titles found"+(l.length>200?", showing the first 200 lines":"");
a.forEach(c=>o.append(row("Clip",c[0],f(c[1])+" long, "+c[2])));l.slice(0,200).forEach(x=>o.append(row(f(x[1]),x[2],D.c[x[0]][0]+", "+D.c[x[0]][2])))}
$("q").oninput=$("s").onchange=go;go()</script></html>"""

def build():
    q = sqlite3.connect(f"file:{D}/clips.sqlite?mode=ro&immutable=1", uri=True)
    C = q.execute("select id,title,seconds,file,transcribed from clip order by title").fetchall(); ix = {c[0]: i for i, c in enumerate(C)}
    L = [[ix[c], round(a, 1), s] for s, c, a in q.execute("select text,clip,start from line order by rowid")]
    data = json.dumps({"c": [[c[1], c[2], c[3], c[4]] for c in C], "l": L}, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    with open(f"{D}/page.tmp", "w", encoding="utf-8") as fh: fh.write(html.replace("__DATA__", data))
    os.replace(f"{D}/page.tmp", f"{D}/Search my clips.html")
    print(len(C), len(L))

if __name__ == "__main__": build()
