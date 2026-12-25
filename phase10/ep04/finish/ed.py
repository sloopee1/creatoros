import cv2,json,sys,subprocess,numpy as np,bisect,math
from PIL import Image,ImageDraw,ImageFont
cv2.setNumThreads(1)
P=json.load(open('/home/claude/ep04/fix/plan14.json')); CAP=json.load(open('cap.json'))
SRC='/home/claude/ep04/draft14.mp4'; W,H,FPS=1920,1080,24; NF=round(P['duration']*FPS)
F=lambda k,s:ImageFont.truetype(f'/usr/share/fonts/opentype/inter/InterDisplay-{k}.otf',s)
RED=(214,45,40); CREAM=(240,232,212)
fr=lambda t:round(t*FPS)
ease=lambda x:1-(1-min(1,max(0,x)))**3
io=lambda x:(lambda x:x*x*(3-2*x))(min(1,max(0,x)))
SEG=[(fr(s['t0']),fr(s['t1']),s) for s in P['segments']]; SA=[s[0] for s in SEG]
BT=[(fr(b['t0']),fr(b['t1']),b) for b in P['beats']]; BA=[b[0] for b in BT]
seg=lambda i:SEG[bisect.bisect_right(SA,i)-1]; bidx=lambda i:bisect.bisect_right(BA,i)-1
FULL=set('h1 h3 h5 a5 a7 b1 b4 b6 b8 b10 b12 d2 d7 d8 e2 e5 e7 e9 e10 e12 f3 g3 g8 v7 e6'.split())
def mode(b):
    t=b['treatment']
    if t=='title_card': return 'board'
    if t=='bite': return 'full'
    if t=='footage': return 'full' if b['id'] in FULL else 'win'
    return 'card'
# ---------- background: dark case-file desk, red light drifting
rng=np.random.default_rng(4)
BW,BH=2160,1220
yy,xx=np.mgrid[0:BH,0:BW].astype(np.float32)
nz=cv2.GaussianBlur(rng.normal(0,1,(BH,BW)).astype(np.float32),(0,0),1.1)*5+cv2.resize(cv2.GaussianBlur(rng.normal(0,1,(153,270)).astype(np.float32),(0,0),6),(BW,BH),interpolation=cv2.INTER_CUBIC)*45
base=26+nz
bg=np.stack([base*1.02,base*.98,base*1.0],-1)
for k in range(-6,20): cv2.line(bg,(k*190,0),(k*190-420,BH),(36,34,35),1,cv2.LINE_AA)
for k in range(1,8): cv2.line(bg,(0,k*160),(BW,k*160-60),(33,31,32),1,cv2.LINE_AA)
g=np.exp(-(((xx-300)/620)**2+((yy-1050)/420)**2)); g2=np.exp(-(((xx-1950)/520)**2+((yy-120)/380)**2))
bg[...,2]+=g*95+g2*60; bg[...,1]+=g*14+g2*8; bg[...,0]+=g*14+g2*10
BG=np.clip(bg,0,255).astype(np.uint8)
def win_geo(wide): return (110,96,1700,712) if wide else (192,44,1536,864)
WA=set(json.load(open('wide.json')))
WIDE={a:(s['params'].get('asset') in WA) for a,_,s in SEG}
def shadow(geo):
    x,y,w,h=geo; m=np.full((H,W),255,np.uint8); cv2.rectangle(m,(x-6,y+4),(x+w+6,y+h+22),70,-1)
    m=cv2.resize(cv2.GaussianBlur(cv2.resize(m,(480,270)),(0,0),7),(W,H)); return cv2.merge([m]*3)
SH={k:shadow(win_geo(k)) for k in(False,True)}
def cam(f,s,dx=0,dy=0): return cv2.warpAffine(f,np.float32([[s,0,(1-s)*W/2+dx],[0,s,(1-s)*H/2+dy]]),(W,H),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
def window(f,i,b0,b1,wide,drop=0):
    p=(i%960)/960; ox=int(120+110*math.sin(2*math.pi*p)); oy=int(70+60*math.cos(2*math.pi*p))
    c=cv2.multiply(BG[oy:oy+H,ox:ox+W],SH[wide],scale=1/255) if not drop else BG[oy:oy+H,ox:ox+W].copy()
    x,y,w,h=win_geo(wide)
    pic=f[140:940] if wide else f
    pic=cv2.resize(pic,(w,h),interpolation=cv2.INTER_AREA)
    y+=int(drop)
    if y<H:
        cv2.rectangle(c,(x-5,y-5),(x+w+4,min(H,y+h+4)),(212,232,240),-1); e=min(H,y+h); c[y:e,x:x+w]=pic[:e-y]
        for cx in(x-5,x+w-47): cv2.rectangle(c,(cx,y-5),(cx+51,y-1),(40,45,214),-1)
    return cam(c,1+.03*(i-b0)/max(1,b1-b0))
# ---------- light sweep
sw=np.zeros((270,960,3),np.float32); X=np.arange(960)[None,:]+np.arange(270)[:,None]*.5
sw+=(np.exp(-((X-520)/90)**2)[...,None]*np.array([70,90,215]))+(np.exp(-((X-560)/26)**2)[...,None]*np.array([120,140,120])); SW=cv2.resize(np.clip(sw,0,255).astype(np.uint8),(3840,1080))
def sweep(f,p):
    o=int((1-p)*1919); return cv2.add(f,cv2.convertScaleAbs(SW[:,o:o+W],alpha=.68*math.sin(math.pi*p)))
# ---------- captions
C1=[fr(c['t'][0])-1 for c in CAP]; cache={}
def capimg(k,a):
    if (k,a) in cache: return cache[k,a]
    if len(cache)>40: cache.clear()
    c=CAP[k]; ln=c['kind']=='line'; f=F('ExtraBoldItalic' if ln else 'ExtraBold',64); pad=30
    sp=f.getlength(' ')+3; w=[f.getlength(x) for x in c['words']]; T=sum(w)+sp*(len(w)-1)
    if T>1660: r=1660/T; f=F('ExtraBoldItalic' if ln else 'ExtraBold',int(64*r)); sp=f.getlength(' ')+3; w=[f.getlength(x) for x in c['words']]; T=sum(w)+sp*(len(w)-1)
    im=Image.new('RGBA',(int(T)+2*pad+20,130),(0,0,0,0)); sh=Image.new('L',im.size,0); ds=ImageDraw.Draw(sh); d=ImageDraw.Draw(im); x=pad+10
    pos=[]
    for q in range(len(w)): pos.append(x); ds.text((x,88),c['words'][q],font=f,fill=255,anchor='ls',stroke_width=6); x+=w[q]+sp
    s=np.array(sh); s=cv2.max(cv2.GaussianBlur(s,(0,0),9),s)
    im=Image.merge('RGBA',[Image.new('L',im.size,8)]*3+[Image.fromarray(s)]); d=ImageDraw.Draw(im)
    if a>=0: d.rounded_rectangle((pos[a]-11,30,pos[a]+w[a]+11,106),12,fill=RED+(255,))
    for q in range(len(w)): d.text((pos[q],88),c['words'][q],font=f,fill=(255,255,255) if (q==a or not ln) else (255,226,150),anchor='ls')
    cache[k,a]=sprite(im); return cache[k,a]
def sprite(im):
    a=np.array(im); return a[...,2::-1].astype(np.uint16),a[...,3:].astype(np.uint16)
def paste(f,sp,x,y,al=1.0):
    c,a=sp; h,w=a.shape[:2]; x0,y0=max(0,x),max(0,y); x1,y1=min(W,x+w),min(H,y+h)
    if x1<=x0 or y1<=y0:return
    c=c[y0-y:y1-y,x0-x:x1-x]; a=a[y0-y:y1-y,x0-x:x1-x]
    if al<1:a=(a*al).astype(np.uint16)
    r=f[y0:y1,x0:x1]; f[y0:y1,x0:x1]=((r*(255-a)+c*a+127)//255).astype(np.uint8)
def caption(f,i,y):
    k=bisect.bisect_right(C1,i)-1
    if k<0:return
    c=CAP[k]; t=i/FPS+.02
    if t>c['off']:return
    a=bisect.bisect_right(c['t'],t+.04)-1; a=max(0,a)
    s=capimg(k,a); n=i-C1[k]; paste(f,s,(W-s[1].shape[1])//2,y-65+(6 if n==0 else 3 if n==1 else 0),.65 if n==0 else 1)
# ---------- labels: who is on screen, and where we are
def tag(a,b):
    f1,f2=F('Black',58),F('Bold',31); w=int(max(f1.getlength(a),f2.getlength(b)))+70
    im=Image.new('RGBA',(w,146),(0,0,0,0)); d=ImageDraw.Draw(im); d.rectangle((0,0,w,146),fill=(14,13,15,225)); d.rectangle((0,0,11,146),fill=RED+(255,))
    d.text((36,68),a,font=f1,fill=CREAM,anchor='ls'); d.text((37,118),b,font=f2,fill=(236,110,100),anchor='ls'); return sprite(im)
def stamp(a):
    f=F('Black',44); w=int(f.getlength(a))+56; im=Image.new('RGBA',(w,80),(0,0,0,0)); d=ImageDraw.Draw(im); d.rectangle((0,0,w,80),fill=RED+(240,)); d.text((28,56),a,font=f,fill=(255,255,255),anchor='ls'); return sprite(im)
LAB=json.load(open('labels.json'))
for l in LAB: l['i0'],l['i1']=fr(l['t0']),fr(l['t1']); l['s']=tag(*l['tag']) if 'tag' in l else stamp(l['stamp'])
def labels(f,i):
    for l in LAB:
        if l['i0']<=i<l['i1']:
            n=i-l['i0']; m=l['i1']-i; e=min(ease(n/7),ease(m/5)); s=l['s']; h,w=s[1].shape[:2]; vis=max(1,int(w*e))
            x,y=l.get('x',0) or (230 if 'tag' in l else 70),l.get('y') or (690 if 'tag' in l else 64)
            paste(f,(s[0][:,:vis],s[1][:,:vis]),x,y)
# ---------- chapter board
TIT=['THE MAN WHO SAW IT FIRST','THE TAIL','THE SLIDES','THE CAGE','STILL RIGHT','THE CASE AGAINST DOAKES','THE VERDICT']; NO=['No. 1','No. 2','No. 3','No. 4','No. 5','THE OTHER SIDE','SIX COUNTS']
PIC=[43.1,133.4,596.3,364.9,462.2,528.4,617.0]
TX=[(120,140),(1160,60),(2200,150),(3240,70),(620,960),(1680,1030),(2740,950)]; TW,TH=900,506; BDW,BDH=4260,1760
def board():
    f=cv2.resize(BG,(BDW,BDH),interpolation=cv2.INTER_CUBIC); f=cv2.convertScaleAbs(f,alpha=1.25); cap=cv2.VideoCapture(SRC)
    im=Image.fromarray(f[...,::-1]); d=ImageDraw.Draw(im)
    for k,(x,y) in enumerate(TX):
        cap.set(cv2.CAP_PROP_POS_MSEC,PIC[k]*1000); _,p=cap.read(); p=p[140:940,250:1672] if k==4 else p; p=cv2.resize(p,(TW,TH),interpolation=cv2.INTER_AREA)
        d.rectangle((x+14,y+18,x+TW+34,y+TH+168),fill=(8,8,9)); d.rectangle((x,y,x+TW+20,y+TH+150),fill=CREAM); im.paste(Image.fromarray(p[...,::-1]),(x+10,y+10))
        z=58
        while F('Black',z).getlength(TIT[k])>TW-30: z-=2
        d.text((x+22,y+TH+58),NO[k],font=F('Bold',32),fill=RED,anchor='ls'); d.text((x+20,y+TH+124),TIT[k],font=F('Black',z),fill=(20,18,20),anchor='ls')
    pin=[(x+TW//2+10,y+16) for x,y in TX]
    return np.array(im)[...,::-1].copy(),pin
BOARD=PIN=None
def chapter(k,n,N):
    global BOARD,PIN
    if BOARD is None: BOARD,PIN=board()
    c=lambda k:(TX[k][0]+TW/2+10,TX[k][1]+(TH+150)/2)
    if k: a=c(k-1);sa=1.45
    else: a=(BDW/2,BDH/2);sa=.62 if W/BDW<.62 else W/BDW
    b=c(k); e=io(n/15); mid=.16*math.sin(math.pi*e)*(1 if k else 0)*3
    s=sa+(1.45-sa)*e-mid+.05*max(0,n-15)/24; x=a[0]+(b[0]-a[0])*e; y=a[1]+(b[1]-a[1])*e
    x=min(max(x,W/2/s),BDW-W/2/s); y=min(max(y,H/2/s),BDH-H/2/s)
    M=np.float32([[s,0,W/2-s*x],[0,s,H/2-s*y]])
    f=cv2.warpAffine(BOARD,M,(W,H),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REFLECT)
    q=lambda p:(int((s*p[0]+M[0,2])*16),int((s*p[1]+M[1,2])*16))
    for j in range(1,k+1):
        u=1 if j<k else e; A,B=PIN[j-1],PIN[j]; E=(A[0]+(B[0]-A[0])*u,A[1]+(B[1]-A[1])*u); cv2.line(f,q(A),q(E),(38,38,205),max(2,int(5*s)),cv2.LINE_AA,4)
    for j in range(7): cv2.circle(f,q(PIN[j]),int(13*s*16),(40,45,214),-1,cv2.LINE_AA,4)
    v=abs(io((n+1)/15)-io(n/15))*math.hypot(b[0]-a[0],b[1]-a[1])*s
    if k and v>25: f=cv2.blur(f,(int(min(61,v*.45)),1))
    return f
CHN={f'CH{k+1}':k for k in range(7)}
# ---------- transitions, by beat
def trans(k):
    if k==0:return None
    p,b=BT[k-1][2],BT[k][2]; mp,mb=mode(p),mode(b)
    if mb=='board': return 'zoom'
    if mp=='board': return 'zoom'
    if mb=='card' or mp=='card': return 'slide'
    if b['treatment']=='bite': return 'zoom' if k%2 else None
    if mb=='win' and mp=='full': return 'drop'
    if mb=='full' and mp=='win': return 'grow'
    return ['slide','sweep','slideL'][k%3]
TL={'zoom':7,'slide':9,'slideL':9,'drop':9,'grow':8,'sweep':11}
def body(f,i,drop=0,wide=None):
    k=bidx(i); b0,b1,b=BT[k]; m=mode(b)
    if m=='board': return chapter(CHN[b['id']],i-b0,b1-b0)
    s0,s1,s=seg(i); w=WIDE.get(s0)
    if m=='win': return window(f,i,b0,b1,w,drop)
    if m=='card':
        if b['treatment']=='case_card' or b['id']=='g7': return cam(f,1+.02*(i-b0)/(b1-b0))
        return cam(f,.88,0,-44)
    n=i-s0
    if not w and s0!=b0 and b['treatment']!='bite' and n<6 and (s0//3)%2==0: return cam(f,1+.055*(1-ease(n/6)))
    return f
def capy(i):
    b=BT[bidx(i)][2]; m=mode(b)
    if m=='win': return 948 if WIDE.get(seg(i)[0]) else 1002
    if m=='card': return 992
    return 950
import os
PSET={int(x[:6]) for x in os.listdir('patch')} if os.path.isdir('patch') else set()   # corrected source frames
def run(i0,i1,emit,want=None):
    """emit(i,frame) for i0<=i<i1; decodes a few frames early so the previous beat exists"""
    s=max(0,i0-120); s=BT[bidx(s)][0]
    pr=subprocess.Popen(['ffmpeg','-v','error','-ss',f'{max(0,s/FPS-.01):.4f}','-i',SRC,'-map','0:v','-frames:v',str(i1-s),'-f','rawvideo','-pix_fmt','bgr24','-'],stdout=subprocess.PIPE,bufsize=1<<24)
    lastb=None;hold=None
    for i in range(s,i1):
        f=np.frombuffer(pr.stdout.read(W*H*3),np.uint8).reshape(H,W,3)
        if i in PSET: f=cv2.imread(f'patch/{i:06d}.png')
        k=bidx(i);b0,b1,b=BT[k];n=i-b0;T=trans(k)
        need=i>=i0 and (want is None or i in want)
        if not(need or i==b1-1 or i==seg(i)[0]): continue
        L=TL.get(T,0)
        if T=='drop' and n<L and hold is not None:
            o=body(f,i,drop=(1-ease((n+1)/L))*1040+0.001)
        else: o=body(f,i)
        if i==b1-1: nexth=o
        if n<L and hold is not None:
            p=(n+1)/L
            if T in('slide','slideL'):
                e=io(p); x=int(W*e); v=abs(io(p)-io(n/L))*W; sg=T=='slide'
                q=np.empty_like(o)
                if x>=W:q=o.copy()
                elif sg: q[:,:W-x]=hold[:,x:]; q[:,W-x:]=o[:,:x]
                else: q[:,x:]=hold[:,:W-x]; q[:,:x]=o[:,W-x:]
                o=cv2.blur(q,(int(max(1,min(101,v*.35))),1))
            elif T=='zoom':
                if n<3: z=cam(hold,1+.12*(n+1)**1.5); o=cv2.GaussianBlur(cv2.resize(z,(W//2,H//2)),(0,0),1+n*2); o=cv2.resize(o,(W,H))
                else: e=1-ease((n-2)/4); z=cam(o,1+.16*e); o=cv2.addWeighted(z,1,z,0,18*e)
            elif T=='grow':
                e=ease(p); wd=win_geo(False); sc=.8+.2*e; w2,h2=int(W*sc)//2*2,int(H*sc)//2*2; q=hold.copy(); y=int((44)*(1-e)+(H-h2)/2*e*0); y=min(y,H-h2); x=(W-w2)//2; q[y:y+h2,x:x+w2]=cv2.resize(o,(w2,h2),interpolation=cv2.INTER_AREA); o=q
            elif T=='sweep':
                if n<2:o=hold.copy()
        if T=='sweep' and n<L:o=sweep(o,(n+1)/(L+1))
        if i==b1-1: pass
        if need:
            o=o.copy() if o.base is not None or not o.flags.writeable or i==b1-1 else o
            if mode(b)!='board' and b['treatment']!='case_card' and b['id']!='g7' and not(n<4 and k and mode(BT[k-1][2])=='board'): caption(o,i,capy(i))
            labels(o,i); emit(i,o)
        if i==b1-1: hold=nexth
    pr.stdout.close();pr.kill()
if __name__=='__main__':
    a,b,out=int(sys.argv[1]),int(sys.argv[2]),sys.argv[3]
    e=subprocess.Popen(['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','bgr24','-s',f'{W}x{H}','-r','24','-i','-','-c:v','libx264','-preset','veryfast','-crf','19','-pix_fmt','yuv420p','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709','-vf','scale=out_color_matrix=bt709','-threads','1',out],stdin=subprocess.PIPE)
    run(a,b,lambda i,f:e.stdin.write(f.tobytes())); e.stdin.close(); sys.exit(e.wait())
