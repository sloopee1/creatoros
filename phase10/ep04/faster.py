"""Raise the cut rate: a long shot gives half its time to the next unused shot of the same scene."""
import subprocess,numpy as np,re,json,os,sys
P='/home/claude/creatoros/phase10/ep04/script.txt'; CL='/home/claude/ep04/clips/'
D=json.load(open('/home/claude/creatoros/phase10/ep04/durations.json')); RE=json.load(open('/home/claude/creatoros/phase10/ep04/reels.json'))
maps={re.sub(r'\W','_',v['id']):v['map'] for v in RE.values()}
names={re.sub(r'[^A-Za-z0-9_]','_',f[:-4]):f for f in os.listdir(CL) if f.endswith('.mp4')}
L=open(P).read().splitlines()
R=re.compile(r'(freeze:)?([A-Za-z0-9_]+)@([\d.]+)-([\d.]+)(\([^)]*\))?')
used={}
for l in L:
    m=re.search(r'ranges="([^"]*)"',l)
    if m:
        for f,k,a,b,_ in R.findall(m[1]): used.setdefault(k,[]).append((float(a),float(b)))
    m=re.search(r'from=(\w+) at=([\d.]+)-([\d.]+)',l)
    if m: used.setdefault(m[1],[]).append((float(m[2]),float(m[3])))
W,H=64,36; S={}
def shots(k):
    if k in S: return S[k]
    p=subprocess.run(['ffmpeg','-v','error','-i',CL+names[k],'-an','-vf',f'fps=24,scale={W}:{H}','-pix_fmt','rgb24','-f','rawvideo','-'],capture_output=True).stdout
    x=np.frombuffer(p,np.uint8).reshape(-1,H,W,3).astype(np.int16); d=np.abs(np.diff(x,axis=0)).mean((1,2,3)); n=len(d)
    base=np.array([np.median(d[max(0,i-6):i+7]) for i in range(n)])
    c=[0]+[i+1 for i in range(n) if d[i]>5 and d[i]>3.5*base[i]+2.5]+[len(x)]
    for q in maps.get(k,[]): c.append(int(round(q[2]*24)))
    c=sorted(set(c)); out=[]
    for a,b in zip(c,c[1:]):
        if b-a<24: continue
        y=x[a+2:b-2]; blue=((y[...,2]>200)&(y[...,0]<40)&(y[...,1]<130)).mean((1,2)).max(); 
        out.append(dict(a=a/24+.09,b=b/24-.12,lum=float(y.mean()),blue=float(blue),mv=float(d[a+2:b-2].mean()),col=y.mean((0,1,2))))
    S[k]=out; return out
def win(k,t):
    for i,q in enumerate(maps.get(k,[])):
        if q[2]-.02<=t<=q[2]+q[1]-q[0]+.02: return i
    return -1
free=lambda k,a,b:not any(a<y and b>x for x,y in used.get(k,[]))
new=0; log=[]
for n,l in enumerate(L):
    m=re.search(r'id=(\w+) ranges="([^"]*)"',l)
    if not m: continue
    out=[]
    for f,k,a,b,ring in R.findall(m[2]):
        a,b=float(a),float(b); ln=b-a
        if f or ln<1.65: out.append(f'{f}{k}@{a:.2f}-{b:.2f}{ring}'); continue
        sh=shots(k); mid=(a+b)/2; i=min(range(len(sh)),key=lambda j:abs((sh[j]['a']+sh[j]['b'])/2-mid) if not sh[j]['a']-.3<=mid<=sh[j]['b']+.3 else -1)
        want=ln*.5; pick=None
        for j in (i+1,i+2,i-1,i+3,i-2,i+4,i-3):
            if not 0<=j<len(sh): continue
            s=sh[j]
            if win(k,s['a']+.1)!=win(k,mid) or abs(s['a']-mid)>14 or s['lum']<13 or s['blue']>.02 or s['mv']>22: continue
            gaps=[]; t=s['a']
            for x,y in sorted(used.get(k,[]))+[(1e9,1e9)]:
                if y<=t: continue
                e=min(x-.02,s['b'])
                if e-t>=want: gaps.append((t,e))
                t=max(t,y+.02)
                if t>=s['b']: break
            if gaps: g=gaps[0]; pick=(g[0],g[0]+want); break
        if not pick: out.append(f'{k}@{a:.2f}-{b:.2f}'); continue
        used[k].append(pick); c=a+ln-want
        one,two=f'{k}@{a:.2f}-{c:.2f}',f'{k}@{pick[0]:.2f}-{pick[1]+.01:.2f}'
        out+= [one,two]; new+=1; log.append((m[1],one,two))
    L[n]=l.replace(m[2],','.join(out))
open(P,'w').write('\n'.join(L)+'\n'); json.dump(log,open('/home/claude/ep04/fix/added.json','w')); print('added',new)
