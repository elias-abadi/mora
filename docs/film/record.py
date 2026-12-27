"""Record what mora's engine does for the film's sentences (key by key) -> trace.js"""
import sys,os,json,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
os.environ["MORA_DATA_DIR"]=tempfile.mkdtemp()
sys.path.insert(0,str(ROOT))
from mora.engine.core import Engine
from mora.settings import DEFAULTS
out={}
for key,lang,typed in [("hook","en","I type fatser than I spell."),
                       ("complete","en","Let me know if you have any ques"),
                       ("fix","en","Have you recieved the invoice"),
                       ("comma","de","Ich glaube dass er morgen kommt.")]:
    c=dict(DEFAULTS,language=lang)
    e=Engine(ROOT/"mora"/"data",language=lang,get_setting=c.get,load_personal=False)
    e.reset(start_certain=False,clean_start=True); doc=""; rows=[]
    for ch in typed:
        before=doc
        for a in e.key(ch):
            if a[0]=="edit": doc=(doc[:-a[1]] if a[1] else doc)+a[2]
        edited=doc!=before; mid=doc; doc+=ch
        s=e.decoder.current
        rows.append(dict(ch=ch,mid=mid if edited else None,doc=doc,sug=s.form if s else None))
    out[key]=rows; print(key,doc)
open("trace.js","w",encoding="utf-8").write("window.TRACE="+json.dumps(out,ensure_ascii=False)+";")
