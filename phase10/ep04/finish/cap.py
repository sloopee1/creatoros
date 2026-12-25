"""Word-timed captions: narration from the voice files, show lines from hand-checked text."""
import json,glob,re
P=json.load(open('/home/claude/ep04/fix/plan14.json'))
V=[json.load(open(f)).get('word_times') for f in glob.glob('/home/claude/ep04/voice/*.json')]
V=[w for w in V if w]
n=lambda s:re.sub(r'[^a-z0-9]','',s.lower())
VO={}
for a in P['audio']:
    if a['kind']!='vo':continue
    b=next(b for b in P['beats'] if b['id']==a['beat'])
    c=[w for w in V if n(''.join(x[0] for x in w))==n(b['text'])]
    if not c: print('NO TIMES',b['id'],b['text']);continue
    w=min(c,key=lambda w:abs(w[-1][2]-a['dur'])); assert w[-1][2]<=a['dur']+.3,(b['id'],w[-1],a['dur'])
    VO[b['id']]=[[x[0],a['t']+x[1],a['t']+x[2]] for x in w]
# show lines: words as heard; | = new caption
LINE={'B_cold':"This is my mind. | Like it or not, Morgan, | this conversation needs to happen.",
'B_creeps':"You give me the ••• creeps, | you know that, Dexter?",
'B_fool':"Why, in a building full of cops, | all supposedly with a keen insight | into the human soul, | is Doakes the only one | who gets the creeps from me?",
'B_tail':"In that entire time, | I haven't had a single night to myself. | Sergeant Doakes makes sure of that.",
'B_na':"I followed him to an NA meeting.",
'B_addict':"Because why would someone | pretend to be an addict if he's not? | Unless he's got something | a hell of a lot worse to hide.",
'B_own':"I'll always be a step ahead of you | for one simple reason. | And what's that? | I own you.",
'B_badge':"I want your gun. | Your badge and your police ID.",
'B_task':"Our primary suspect | is someone you know well, | Sergeant James Doakes.",
'B_right':"I always knew there was something with you. | But this... | What can I say? | You were right about me.",
'B_same':"You're a killer. | I catch killers. | So do I. | I caught you.",
'B_away':"Just stay away from me.",
'B_turn':"I'm thinking about turning myself in.",
'B_call':"That's a good call, Morgan. | That's a tough call.",
'B_laguerta':"We can't ignore the facts. | The Bay Harbor Butcher | took blood slides from his victims. | Dexter is a blood spatter analyst, | and Doakes always thought | there was something off about Dexter.",
'B_vision':"You were right about me all along. | No, I was wrong.",
'B_vault':"Funny thing is, | he had a Bay Harbor Butcher, you know, | James Doakes nameplate, | but nothing else...",
'B_hostile':"You just bumped into your superior. | I believe you owe Detective Batista | an apology.",
'B_surprise':"Surprise."}
B=json.load(open('/home/claude/ep04/fix/bites.json'))
import difflib
def align(bid,t0,dur):
    want=[(w,g) for g,ch in enumerate(LINE[bid].split('|')) for w in ch.split()]
    got=[x for x in B[bid]]
    A=[n(w) or '#' for w,_ in want]; G=[n(x[0]) for x in got]; T=[None]*len(A)
    for tag,i1,i2,j1,j2 in difflib.SequenceMatcher(None,A,G,False).get_opcodes():
        if tag=='equal' or (tag=='replace' and i2-i1==j2-j1):
            for k in range(i2-i1): T[i1+k]=got[j1+k][1]
    for i in range(len(T)):
        if T[i] is None:
            p=T[i-1] if i else 0; q=next((x for x in T[i+1:] if x is not None),dur-.2); T[i]=p+min(.3,(q-p)/2)
    out=[]
    for i,(w,g) in enumerate(want):
        nx=T[i+1] if i+1<len(T) else min(dur,T[i]+.6)
        out.append([w,t0+T[i],t0+min(nx,T[i]+.7),g])
    return out
CH=[]
def add(ws,kind):
    CH.append(dict(kind=kind,words=[w[0] for w in ws],t=[w[1] for w in ws],end=ws[-1][2]))
for b in P['beats']:
    if b['treatment']=='bite' and b['id'] in LINE:
        ws=align(b['id'],b['t0'],b['t1']-b['t0'])
        for g in sorted({w[3] for w in ws}): add([w for w in ws if w[3]==g],'line')
        CH[-1]['cap']=b['t1']
    elif b['id'] in VO and b['id']!='g7':
        ws=VO[b['id']]; N=len(ws); W=[w[0] for w in ws]
        KEEP=['bay harbor','harbor butcher',"harbor butcher's",'miami metro','dexter morgan','james doakes','joey quinn','leon prater','agent lundy','special agent','new york','task force','narcotics anonymous','special forces','two seasons','season two','even locked','drug problem',"dead man's",'bad fit','blood slides','cover story','twenty years','two men','stops staring','suspended while']
        BAD=set('a an the of to in on at his her and for that he she by with is was it its or but who my your no not every one so into from about i as has had did does if because just still even then more been an being all this what when while up those they'.split())
        AUX=("n't","'s","s'")
        def cost(i,j):
            L=len(' '.join(W[i:j])); c=0
            if L>38: return 1e6
            c+=max(0,L-32)**2*.6+max(0,14-L)**2*.25+6
            last=W[j-1]
            if j<N:
                if re.search(r'[.?!]$',last): c-=14
                elif re.search(r'[,:;]$',last): c-=9
                else:
                    c+=8
                    if n(last) in BAD: c+=16
                    if last.lower().endswith(AUX): c+=12
                    if n(W[j]) in ('and','but','because','who','so','that','while','for','with','from','in','than','over','until','when','as','where'): c-=7
                    pr=re.sub(r"[^a-z' ]",'',(last+' '+W[j]).lower())
                    if any(k in pr for k in KEEP): c+=60
            for k in range(i,j-1):
                if re.search(r'[.?!]$',W[k]): c+=45
                elif re.search(r'[:]$',W[k]): c+=12
            return c
        best=[0]+[1e9]*N; fr=[0]*(N+1)
        for j in range(1,N+1):
            for i in range(max(0,j-10),j):
                v=best[i]+cost(i,j)
                if v<best[j]: best[j]=v;fr[j]=i
        cut=[];j=N
        while j: cut.append((fr[j],j)); j=fr[j]
        for i,j in reversed(cut): add(ws[i:j],'vo')
CH.sort(key=lambda c:c['t'][0])
for a,b in zip(CH,CH[1:]): a['off']=min(a['end']+.35,b['t'][0],a.get('cap',9e9))
CH[-1]['off']=CH[-1]['end']+.3
json.dump(CH,open('cap.json','w'))
if __name__=='__main__':
    print(len(CH),max(len(' '.join(c['words'])) for c in CH))
    for c in CH: print(round(c['t'][0],2),round(c['off']-c['t'][0],2),c['kind'][0],' '.join(c['words']))
