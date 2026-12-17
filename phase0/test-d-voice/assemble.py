# CreatorOS Phase 0, test D: build the blind listening pack. Test code.
# Same 22 narration lines in three voices, cut into 6 clips, loudness matched, provider names removed.
import json, os, random, subprocess, sys, numpy as np, soundfile as sf
SRC='/mnt/user-data/uploads/HQ/tvclips/dexter-ep02'; RAW='/tmp/vd/raw'; OUT='/tmp/vd/pack'; TMP='/tmp/vd/tmp'
PICK=[0,1,8,9,15,16,23,24,31,32,38,40,41,48,49,55,57,66,67,75,76,81]
GROUPS=[PICK[0:4],PICK[4:8],PICK[8:12],PICK[12:16],PICK[16:19],PICK[19:22]]
ENG={'elevenlabs_mark':lambda i:f'{SRC}/vo/lines/{i}.wav','kokoro_am_michael':lambda i:f'{RAW}/am_michael_{i}.wav','kokoro_am_fenrir':lambda i:f'{RAW}/am_fenrir_{i}.wav'}
os.makedirs(OUT,exist_ok=True); os.makedirs(TMP,exist_ok=True)
def run(a): subprocess.run(a,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
TRIM='silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse'
rng=random.Random(int.from_bytes(os.urandom(8),'big')); names=list(ENG); rng.shuffle(names)
key={'X':names[0],'Y':names[1],'Z':names[2],'play_order':{}}; stats={}
for letter in 'XYZ':
    e=key[letter]; tot=0
    for c,g in enumerate(GROUPS,1):
        parts=[]
        for i in g:
            p=f'{TMP}/{letter}_{i}.wav'; run(['ffmpeg','-y','-i',ENG[e](i),'-af',TRIM+',aresample=48000','-ac','1',p]); parts.append(p)
            s,sr=sf.read(p); tot+=len(s)/sr
        lst=f'{TMP}/{letter}_{c}.txt'; open(lst,'w').write(''.join(f"file '{p}'\nfile '{TMP}/gap.wav'\n" for p in parts))
        if not os.path.exists(f'{TMP}/gap.wav'): run(['ffmpeg','-y','-f','lavfi','-i','anullsrc=r=48000:cl=mono','-t','0.35',f'{TMP}/gap.wav'])
        run(['ffmpeg','-y','-f','concat','-safe','0','-i',lst,'-af','loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000','-ac','1','-c:a','libmp3lame','-b:a','192k',f'{OUT}/clip{c}_{letter}.mp3'])
    stats[e]={'speech_seconds':round(tot,1)}
for c in range(1,len(GROUPS)+1):
    o=list('XYZ'); rng.shuffle(o); key['play_order'][f'clip{c}']=''.join(o)
V={x['id']:x['vo'] for x in json.load(open(f'{SRC}/vo_lines.json'))}; words=sum(len(V[i].split()) for i in PICK)
for e in stats: stats[e]['words_per_minute']=round(words/stats[e]['speech_seconds']*60)
json.dump({'key':key,'stats':stats,'words':words},open('/tmp/vd/key_SEALED.json','w'),indent=1)
with open(f'{OUT}/script.txt','w') as f:
    for c,g in enumerate(GROUPS,1): f.write(f'Clip {c}\n'+'\n'.join(V[i] for i in g)+'\n\n')
print(json.dumps(stats), key['play_order'])
