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
def pad(ms,d,cut,a=1.1,r=1.6):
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
    cut=380 if t<4 else 560 if t<12 else 700 if t<24 else 420 if t<32 else 620 if t<48 else 400 if t<54 else 750
    if t<56:add(pad(ch,2.05 if t<54 else 4.3,cut),t,.34*level(t),0,.5)
for b in range(4,54):                       # one soft note a second, a second voice every other
    t=float(b);ch=bars[int(t//2)*2];m=ch[[0,2,4,1,3,2,4,3][b%8]]+12
    add(pluck(m,1.8,.25),t,.06,(-.35 if b%2 else .35),.9)
    if b%2 and t>=8:add(pluck(ch[(b//2)%5]+12,1.8,.15),t+.5,.032,(.5 if b%4==1 else -.5),.9)
for t,ch in bars.items():                  # one long bass note per bar
    if 8<=t<54:
        r=ch[0]-12 if ch[0]>=48 else ch[0];x=T(2.3)
        add(np.sin(2*np.pi*f(r)*x)*np.minimum(1,x/.25)*np.clip((2.3-x)/.7,0,1),t,.075)
i=0;pop=0
for e in json.load(open('events.json')):
    t,k,v=e['t'],e['k'],e['v'];i+=1
    if k in('key','space','tab'):add(key('space' if k!='key' else 'key',i),t,.13*v*(1.15 if k=='tab' else 1),(rng.random()-.5)*.5,.10)
    elif k=='fix':
        for j,m in enumerate((76,83,88)):add(pluck(m,1.2,.5),t+j*.09,.065,(j-1)*.3,.9)
    elif k=='hit':add(hit(),t,.16,0,.3);[add(pluck(m,1.6,.6),t+j*.12,.06,(j-1.5)*.35,.9) for j,m in enumerate((72,76,79,86))]
    elif k=='whoosh':add(whoosh(),t-.1,.07,0,.4)
    elif k=='sweep':add(whoosh(.8,.5),t,.04,0,.4)
    elif k=='rise':
        for j,m in enumerate((64,67,71,74,76,79,83)):add(pluck(m,.8,.6),t+j*.12,.035+.004*j,(-1)**j*.4,.8)
    elif k=='tick':add(pluck(81+(i%3)*0,.25,.4),t,.045*v,(rng.random()-.5)*.8,.5)
    elif k=='pop':add(pluck((57 if v==1 else 64+[0,3,7,10,12][pop%5]),.3,.4),t,.07*v+.015,(rng.random()-.5)*.6,.4);pop+=v<1
# reverb
def rev(x,s):
    g=np.random.default_rng(s);t=T(2.4);ir=filt(g.normal(size=len(t)),250,5200)*np.exp(-t*2.9)*np.minimum(1,t/.012);ir/=np.sqrt((ir**2).sum())
    n=len(x)+len(ir);n=1<<(n-1).bit_length();return np.fft.irfft(np.fft.rfft(x,n)*np.fft.rfft(ir,n),n)[:len(x)]
a=L+.55*rev(WL,1);b=R+.55*rev(WR,2)
x=np.stack([a,b],1)[:N];x=np.stack([filt(x[:,0],28),filt(x[:,1],28)],1)
fade=np.ones(N);n=int(1.6*SR);fade[-n:]=np.linspace(1,0,n)**1.5;x*=fade[:,None]
rms=np.sqrt((x**2).mean());x*=10**(-25/20)/rms;x=np.clip(x,-.7,.7) # quiet on purpose
w=wave.open('audio.wav','wb');w.setnchannels(2);w.setsampwidth(2);w.setframerate(SR);w.writeframes((x*32767).astype('<i2').tobytes());w.close()
for s in range(0,60,4):print(s,round(20*np.log10(np.sqrt((x[s*SR:(s+4)*SR]**2).mean())+1e-9),1),end=' | ')
