import json, time, sys, os, numpy as np, soundfile as sf
SRC='/mnt/user-data/uploads/HQ/tvclips/dexter-ep02'
PICK=[0,1,8,9,15,16,23,24,31,32,38,40,41,48,49,55,57,66,67,75,76,81]
V={x['id']:x['vo'] for x in json.load(open(f'{SRC}/vo_lines.json'))}
def f0(x, sr):
    # median pitch of voiced frames by autocorrelation, 60-400 Hz
    x=x.astype(np.float32); n=int(0.04*sr); hop=int(0.02*sr); out=[]
    lo,hi=int(sr/400),int(sr/60)
    for i in range(0,len(x)-n,hop):
        w=x[i:i+n]; w=w-w.mean()
        if np.sqrt((w**2).mean())<0.02: continue
        ac=np.correlate(w,w,'full')[n-1:]; 
        if ac[0]<=0: continue
        k=lo+int(np.argmax(ac[lo:hi]))
        if ac[k]/ac[0]>0.45: out.append(sr/k)
    return round(float(np.median(out)),1) if out else None
mode=sys.argv[1]
if mode=='probe':
    from kokoro_onnx import Kokoro
    k=Kokoro('/tmp/kk/kokoro.onnx','/tmp/kk/voices.bin')
    t=V[1]
    for v in ['am_michael','am_fenrir','am_puck','am_adam','am_onyx','bm_george','bm_lewis']:
        t0=time.time(); s,sr=k.create(t,voice=v,speed=1.0,lang='en-us'); w=time.time()-t0
        print('kokoro',v,'dur',round(len(s)/sr,1),'gen_s',round(w,1),'f0',f0(s,sr),flush=True)
    import sherpa_onnx
    d='/tmp/vd/vits-melo-tts-en'
    cfg=sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(vits=sherpa_onnx.OfflineTtsVitsModelConfig(model=f'{d}/model.onnx',lexicon=f'{d}/lexicon.txt',tokens=f'{d}/tokens.txt'),num_threads=2,provider='cpu'))
    tts=sherpa_onnx.OfflineTts(cfg); print('melo speakers',tts.num_speakers,'sr',tts.sample_rate)
    for sid in range(max(1,tts.num_speakers)):
        t0=time.time(); a=tts.generate(t,sid=sid,speed=1.0); w=time.time()-t0; s=np.array(a.samples,dtype=np.float32)
        print('melo sid',sid,'dur',round(len(s)/a.sample_rate,1),'gen_s',round(w,1),'f0',f0(s,a.sample_rate),flush=True)
    s,sr=sf.read(f'{SRC}/vo/lines/1.wav'); print('elevenlabs line1 dur',round(len(s)/sr,1),'f0',f0(s,sr))
if mode=='make':
    from kokoro_onnx import Kokoro
    k=Kokoro('/tmp/kk/kokoro.onnx','/tmp/kk/voices.bin'); os.makedirs('/tmp/vd/raw',exist_ok=True); log=[]
    for v in sys.argv[2:]:
        for i in PICK:
            t0=time.time(); s,sr=k.create(V[i],voice=v,speed=1.0,lang='en-us'); w=time.time()-t0
            sf.write(f'/tmp/vd/raw/{v}_{i}.wav',s,sr); log.append({'voice':v,'line':i,'audio_s':round(len(s)/sr,2),'gen_s':round(w,2)}); print(v,i,log[-1],flush=True)
        json.dump(log,open(f'/tmp/vd/raw/kokoro_{v}_log.json','w'))
    import sherpa_onnx
    d='/tmp/vd/vits-melo-tts-en'
    cfg=sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(vits=sherpa_onnx.OfflineTtsVitsModelConfig(model=f'{d}/model.onnx',lexicon=f'{d}/lexicon.txt',tokens=f'{d}/tokens.txt'),num_threads=2,provider='cpu'))
    tts=sherpa_onnx.OfflineTts(cfg); mlog=[]
    for i in PICK[:4]:
        t0=time.time(); a=tts.generate(V[i],sid=4,speed=1.0); w=time.time()-t0; s=np.array(a.samples,dtype=np.float32)
        sf.write(f'/tmp/vd/raw/melo4_{i}.wav',s,a.sample_rate); mlog.append({'line':i,'audio_s':round(len(s)/a.sample_rate,2),'gen_s':round(w,2)})
    json.dump(mlog,open('/tmp/vd/raw/melo_log.json','w')); print('MAKE_DONE',flush=True)
