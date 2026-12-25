"""An original quiet bed: slow minor-key pads, a soft low pulse and a little air. Written here; no samples, no borrowed tune."""
import numpy as np,wave,sys
sr=48000;T=float(sys.argv[1]);n=int(T*sr);rng=np.random.default_rng(7);L=np.zeros(n,np.float32);R=np.zeros(n,np.float32)
hz=lambda m:440*2**((m-69)/12)
prog=[[45,57,60,64],[41,53,57,64],[43,55,58,62],[40,52,56,59],[45,57,60,67],[50,53,57,65],[41,56,60,63],[40,52,59,62]]   # A minor colours, 9 s each
bar=9.0;i=0
while i*bar<T:
    c=prog[(i+(i//8)*3)%8];d=bar+4.5;m=int(d*sr);a=int(i*bar*sr);m=min(m,n-a);t=np.arange(m)/sr
    env=np.minimum(1,t/3.5)*np.minimum(1,np.maximum(0,(d-t))/4.5); env=env*env*(3-2*env)
    for q,note in enumerate(c):
        f=hz(note)
        for det,side in((-.22,0),(.0,2),(.25,1)):
            ph=rng.random()*6.28;s=np.zeros(m,np.float32)
            for h,g in((1,1),(2,.34),(3,.13),(4,.05)): s+=(g*np.sin(2*np.pi*f*h*t*(1+det/600)+ph*h+.5*np.sin(2*np.pi*.11*t+q))).astype(np.float32)
            s*=(env*(.5 if q==0 else .3)*(1+.18*np.sin(2*np.pi*.07*t+q*1.7))).astype(np.float32)
            if side!=1:L[a:a+m]+=s*.8
            if side!=0:R[a:a+m]+=s*.8
    for b in(0,4.5):                                  # one soft low heartbeat every 4.5 s
        k=a+int(b*sr);mm=min(int(1.2*sr),n-k)
        if mm>0:
            u=np.arange(mm)/sr;p=np.sin(2*np.pi*(48*u+5*(1-np.exp(-u*18))))*np.exp(-u*5)*np.minimum(1,u/.02)*.9;L[k:k+mm]+=p;R[k:k+mm]+=p
    i+=1
air=rng.standard_normal(n).astype(np.float32);k=np.ones(24)/24;air=np.convolve(air,k,'same').astype(np.float32)*.25;L+=air;R+=np.roll(air,731)
x=np.stack([L,R],1);x/=np.abs(x).max()*1.3;f=int(2*sr);x[:f]*=np.linspace(0,1,f)[:,None];x[-f:]*=np.linspace(1,0,f)[:,None]
w=wave.open(sys.argv[2],'wb');w.setnchannels(2);w.setsampwidth(2);w.setframerate(sr);w.writeframes((x*32767).astype(np.int16).tobytes());w.close()
