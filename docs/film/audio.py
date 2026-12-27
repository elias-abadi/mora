import json,numpy as np,wave
SR=48000;D=60;N=SR*D;rng=np.random.default_rng(4)
L=np.zeros(N+SR*4);R=L.copy();WL=L.copy();WR=L.copy() # dry, wet send
f=lambda m:440*2**((m-69)/12)
def add(x,t,v=1,pan=0,wet=0.):
    i=int(t*SR)
    if i<0 or i>=N:return
    n=min(len(x),len(L)-i);a=np.cos((pan+1)*np.pi/4)*v;b=np.sin((pan+1)*np.pi/4)*v
    L[i:i+n]+=x[:n]*a;R[i:i+n]+=x[:n]*b;WL[i:i+n]+=x[:n]*a*wet;WR[i:i+n]+=x[:n]*b*wet
def T(d):return np.arange(int(d*SR))/SR
def filt(x,lo=None,hi=None,o=2):
    X=np.fft.rfft(x);q=np.fft.rfftfreq(len(x),1/SR)+1e-9
    if hi:X/=np.sqrt(1+(q/hi)**(2*o))
    if lo:X/=np.sqrt(1+(lo/q)**(2*o))
    return np.fft.irfft(X,len(x))
def pad(ms,d,cut,a=.6,r=.9):
    t=T(d+r);out=np.zeros_like(t)
    for m in ms:
        for det in(-.06,.05,0):
            p=f(m+det)*t+rng.random();out+=2*(p%1)-1
    env=np.minimum(1,t/a)*np.where(t>d,np.clip(1-(t-d)/r,0,1)**1.5,1)
    return filt(out/len(ms)/3,90,cut)*env
def pluck(m,d=.7,b=1.):
    t=T(d);return (np.sin(2*np.pi*f(m)*t)+.35*b*np.sin(4*np.pi*f(m)*t)*np.exp(-t*14)+.12*b*np.sin(6*np.pi*f(m)*t)*np.exp(-t*22))*np.exp(-t*6.5)*np.minimum(1,t/.003)
def key(kind,i):
    d=.09;t=T(d);n=rng.normal(size=len(t));top=filt(n,1800,6500)*np.exp(-t*150);body=np.sin(2*np.pi*(150 if kind=='space' else 215+rng.random()*30)*t)*np.exp(-t*70)
    up=np.roll(filt(rng.normal(size=len(t)),2500,7000)*np.exp(-t*220),int(.055*SR));up[:int(.055*SR)]=0
    return top*.55+body*(.75 if kind=='space' else .4)+up*.16
def kick():
    t=T(.32);return np.sin(2*np.pi*(46*t+ (1-np.exp(-t*32))*3.0))*np.exp(-t*11)
def hat():
    t=T(.05);return filt(rng.normal(size=len(t)),7000)*np.exp(-t*90)
def whoosh(d=.95,peak=.62):
    t=T(d);n=rng.normal(size=len(t));e=np.where(t<peak*d,(t/(peak*d))**2.4,np.exp(-(t-peak*d)*9));a=filt(n,250,1400);b=filt(n,1200,7000);m=np.clip(t/(peak*d),0,1);return(a*(1-m)+b*m*.8)*e
def hit():
    t=T(2.6);return np.sin(2*np.pi*(41*t+(1-np.exp(-t*14))*2.4))*np.exp(-t*2.0)+filt(rng.normal(size=len(t)),200,1500)*np.exp(-t*12)*.25
# harmony: two seconds a bar
F=[53,60,64,67,69];Am=[57,60,64,67,71];C=[48,55,64,67,74];G=[55,59,62,69,74];Dm=[50,57,60,65,64]
bars={0:Am,2:Am,4:F,6:F,8:C,10:G,12:F,14:Am,16:C,18:G,20:F,22:Am,24:Dm,26:Dm,28:Dm,30:Am,32:C,34:F,36:G,38:G,40:F,42:Am,44:C,46:G,48:Dm,50:Dm,52:F,54:C,56:C,58:C}
def level(t):
    return .5 if t<4 else .8 if t<8 else 1. if t<24 else .62 if t<32 else .9 if t<40 else 1. if t<48 else .55 if t<54 else 1.
for t,ch in bars.items():
    cut=420 if t<4 else 900 if t<12 else 1300 if t<24 else 520 if t<32 else 1100 if t<48 else 480 if t<54 else 1500
    if t<56:add(pad(ch,2.05 if t<54 else 4.3,cut),t,.34*level(t),0,.5)
groove=lambda t:(12<=t<24.4) or (40<=t<47.4)
for b in range(16,int(56*4)):              # 8th-note arpeggio
    t=b*.25
    if t>=54.0:break
    ch=bars[int(t//2)*2];sparse=(24.4<=t<31.9) or (48<=t<54) or t<8
    if sparse and b%4: continue
    m=ch[[0,2,4,1,3,2,4,3][b%8]]+12
    add(pluck(m,b=.6 if sparse else 1),t,(.075 if sparse else .1)*(1.15 if b%4==0 else .9),(-.45 if b%2 else .45),.55)
    if not sparse:add(pluck(m,b=.3),t+.375,.035,(.7 if b%2 else -.7),.6)
for b in range(0,120):
    t=b*.5
    if groove(t):
        add(kick(),t,.42);add(hat(),t+.25,.07,.2,.1)
    if (groove(t) or 34<=t<39.5) :
        r=bars[int(t//2)*2][0];r=r-12 if r>=48 else r
        x=T(.46);bass=(np.sin(2*np.pi*f(r)*x)+.3*np.sin(4*np.pi*f(r)*x))*np.minimum(1,x/.012)*np.exp(-x*3.2);add(bass,t+(.25 if groove(t) else 0),.23)
i=0;pop=0
for e in json.load(open('events.json')):
    t,k,v=e['t'],e['k'],e['v'];i+=1
    if k in('key','space','tab'):add(key('space' if k!='key' else 'key',i),t,.30*v*(1.25 if k=='tab' else 1),(rng.random()-.5)*.5,.10)
    elif k=='fix':
        for j,m in enumerate((76,83,88)):add(pluck(m,1.2,.5),t+j*.055,.13,(j-1)*.3,.8)
    elif k=='hit':add(hit(),t,.6,0,.25);[add(pluck(m,1.6,.6),t,.09,(j-1.5)*.35,.9) for j,m in enumerate((72,76,79,86))]
    elif k=='whoosh':add(whoosh(),t-.1,.26,0,.3)
    elif k=='sweep':add(whoosh(.8,.5),t,.13,0,.3)
    elif k=='rise':
        for j,m in enumerate((64,67,71,74,76,79,83)):add(pluck(m,.8,.6),t+j*.1,.07+.008*j,(-1)**j*.4,.8)
    elif k=='tick':add(pluck(81+(i%3)*0,.25,.4),t,.10*v,(rng.random()-.5)*.8,.5)
    elif k=='pop':add(pluck((57 if v==1 else 64+[0,3,7,10,12][pop%5]),.3,.4),t,.17*v+.03,(rng.random()-.5)*.6,.4);pop+=v<1
# reverb
def rev(x,s):
    g=np.random.default_rng(s);t=T(2.4);ir=filt(g.normal(size=len(t)),250,5200)*np.exp(-t*2.9)*np.minimum(1,t/.012);ir/=np.sqrt((ir**2).sum())
    n=len(x)+len(ir);n=1<<(n-1).bit_length();return np.fft.irfft(np.fft.rfft(x,n)*np.fft.rfft(ir,n),n)[:len(x)]
a=L+.55*rev(WL,1);b=R+.55*rev(WR,2)
x=np.stack([a,b],1)[:N];x=np.stack([filt(x[:,0],28),filt(x[:,1],28)],1)
fade=np.ones(N);n=int(1.6*SR);fade[-n:]=np.linspace(1,0,n)**1.5;x*=fade[:,None]
x/=np.abs(x).max();x=np.tanh(1.7*x)/np.tanh(1.7)*.89
w=wave.open('audio.wav','wb');w.setnchannels(2);w.setsampwidth(2);w.setframerate(SR);w.writeframes((x*32767).astype('<i2').tobytes());w.close()
for s in range(0,60,4):print(s,round(20*np.log10(np.sqrt((x[s*SR:(s+4)*SR]**2).mean())+1e-9),1),end=' | ')
