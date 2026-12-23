"""The clip store: one searchable database of every clip held and every line spoken in it. It holds no video itself.
  python3 store.py build            rebuild clips.sqlite from catalogue.json and transcripts/
  python3 store.py find "words"     clips where those words are said, with file and time"""
import csv, json, os, sqlite3, sys
D = os.path.dirname(os.path.abspath(__file__)); DB = f"{D}/clips.sqlite"
def build():
    c = json.load(open(f"{D}/catalogue.json", encoding="utf-8")); tmp = os.path.join(os.environ.get("TMPDIR", "/tmp"), "clips.sqlite")
    if os.path.exists(tmp): os.remove(tmp)
    q = sqlite3.connect(tmp)
    q.executescript("create table clip(id text primary key,title text,channel text,published text,seconds int,file text,rights text,transcribed int);create virtual table line using fts5(text,clip unindexed,start unindexed,stop unindexed,tokenize='porter unicode61');")
    n = 0
    for k, v in c["held"].items():
        t = f"{D}/transcripts/{k}.json"; L = json.load(open(t, encoding="utf-8"))["lines"] if os.path.exists(t) else None
        q.execute("insert into clip values(?,?,?,?,?,?,?,?)", (k, v.get("title"), v.get("channel"), v.get("published"), v.get("seconds"), v["file"], "commentary use, needs sign-off per video", L is not None))
        for a, b, s in L or []: q.execute("insert into line values(?,?,?,?)", (s, k, a, b)); n += 1
    q.commit(); q.close()
    with open(tmp, "rb") as a, open(DB, "wb") as b: b.write(a.read())
    print(len(c["held"]), "clips,", n, "spoken lines")
def find(words, limit=20):
    q = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    m = " ".join('"' + w.replace('"', "") + '"' for w in words.split())
    return q.execute("select line.text,start,stop,clip.title,clip.file from line join clip on clip.id=line.clip where line match ? order by rank limit ?", (m, limit)).fetchall()
if __name__ == "__main__":
    if sys.argv[1:2] == ["find"]:
        for s, a, b, t, f in find(" ".join(sys.argv[2:])): print(f"{int(a)//60}:{int(a)%60:02d}  {s}\n        {t}  [{f}]")
    elif sys.argv[1:2] == ["build"]: build()
    else: sys.exit(__doc__)
