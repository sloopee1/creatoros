"""Original movement sounds: soft whoosh, low hit, tick. All synthesised."""
import numpy as np,wave,json
from scipy.signal import butter,sosfilt
import cv2
from ed import BT,trans,mode,LAB,NF
sr=48000; o=np.zeros((int(NF/24*sr)+sr,2),np.float32); r=np.random.default_rng(7)
def bp(x,a,b): return sosfilt(butter(2,[a,b],'bandpass',fs=sr,output='sos'),x)
def whoosh(d,lo,hi):
    n=int(d*sr); t=np.linspace(0,1,n); x=r.normal(0,1,n); a=bp(x,lo,lo*2.5); b=bp(x,hi*.5,hi); e=np.sin(np.pi*t**.7)**2; y=(a*(1-t)+b*t*.6)*e; return y/np.abs(y).max()
def hit():
    t=np.arange(int(.9*sr))/sr; y=np.sin(2*np.pi*(46*t+22*(1-np.exp(-t*18))/18*3))*np.exp(-t*5)+.12*bp(r.normal(0,1,len(t)),150,900)*np.exp(-t*40); return y/np.abs(y).max()
def tick():
    t=np.arange(int(.05*sr))/sr; y=bp(r.normal(0,1,len(t)),1500,5000)*np.exp(-t*120); return y/np.abs(y).max()
def put(y,t,g,pan=0):
    i=max(0,int(t*sr)); o[i:i+len(y),0]+=y*g*(1-pan); o[i:i+len(y),1]+=y*g*(1+pan)
for k in range(1,len(BT)):
    T=trans(k); t=BT[k][0]/24
    if mode(BT[k][2])=='board': put(whoosh(.7,200,2600),t+.0,.13); put(hit(),t+.6,.30)
    elif T in('slide','slideL','drop'): put(whoosh(.42,300,3200),t-.06,.075,.25 if T=='slideL' else -.25)
    elif T in('zoom','grow'): put(whoosh(.34,160,1500),t-.08,.07)
    elif T=='sweep': put(whoosh(.6,900,5000),t-.05,.035)
for l in LAB: put(tick(),l['i0']/24,.09); put(tick(),l['i0']/24+.09,.06)
o=o[:int(NF/24*sr)]; w=wave.open('sfx.wav','wb'); w.setnchannels(2);w.setsampwidth(2);w.setframerate(sr);w.writeframes((np.clip(o,-1,1)*32767).astype('<i2').tobytes())
