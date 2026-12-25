rm -f part*.mp4 done; 
python3 - > jobs <<'E'
import json
P=json.load(open('../fix/plan14.json')); B=[round(b['t0']*24) for b in P['beats']]; N=round(P['duration']*24); c=[0]
for k in range(1,8): c.append(min(B,key=lambda x:abs(x-N*k/8)))
c.append(N)
for k in range(8): print(c[k],c[k+1],f'part{k}.mp4')
E
xargs -P2 -L1 python3 ed.py < jobs && touch done
