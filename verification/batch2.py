import eng,json,sys,glob,os,resource,collections,shutil
import pymupdf
from pathlib import Path
from batch import sub,pagetexts,pseudo
N=4
DROP={'en-paper-docling2','zh-gov-irs-p334','zh-brochure-epa2'}
def diff(a,b): return sum(1 for x,y in zip(a,b) if x!=y)+abs(len(a)-len(b))
def main(part,parts):
    B='run/e%d'%part; os.makedirs(B,exist_ok=True); os.makedirs('run/out',exist_ok=True); R='res3_%d.jsonl'%part
    done={json.loads(l)['f'] for l in open(R)} if os.path.exists(R) else set()
    fs=[f for f in sorted(glob.glob('../cand/*.pdf'),key=os.path.getsize) if Path(f).stem not in DROP]
    for f in fs[part::parts]:
        nm=Path(f).stem
        if nm in done: continue
        r={'f':nm}
        try:
            pc=pymupdf.open(f).page_count; off=0 if pc<12 else 6
            li='zh' if nm.startswith('zh') else 'en'; lo='en' if li=='zh' else 'zh-CN'
            ch=f'{B}/{nm}.pdf'; n=sub(f,off,off+N-1,ch); r['pages']=n; w0=f'{B}/w'
            def go(pdf,lang=lo,fn=None,**kw):
                t,res,w,c=eng.run(pdf,w0,li,lang,fn=fn,**kw); q=pagetexts(w0); r.setdefault('cross',[]).append(pagetexts.cross); return t,res,w,c,q
            t,res,w,c,P=go(ch,no_dual=True); r.update(segs=sum(map(len,P)),wall=w,cpu=c,single=len(t.single),labels=dict(collections.Counter(l for _,l in t.calls)))
            r['dup_texts']=sum(v-1 for k,v in collections.Counter(x for p in P for x in p).items() if v>1 and any(ch.isalpha() for ch in k))
            t2,res,w,c,Q=go(ch,fn=pseudo); r['rerun_filled']=[diff(a,b) for a,b in zip(P,Q)]; r['render_wall_cpu']=[w,c]; r['fill_single']=len(t2.single)
            r['render_pages']=pymupdf.open(res.mono_pdf_path).page_count
            shutil.copy(res.mono_pdf_path,f'run/out/{nm}.mono.pdf'); shutil.copy(res.dual_pdf_path,f'run/out/{nm}.dual.pdf')
            _,_,_,_,Q=go(ch,lang='ja',no_dual=True); r['other_lang']=[diff(a,b) for a,b in zip(P,Q)]
            if n>1:
                _,_,_,_,Q=go(ch,no_dual=True,pages='2'); q=[x for x in Q if x]; r['page2_only']=diff(P[1],q[0] if q else [])
            if pc>=off+2*N:
                big=f'{B}/big.pdf'; sub(f,off,off+2*N-1,big); _,_,_,_,Q=go(big,no_dual=True); r['chunk_vs_8p']=[diff(a,b) for a,b in zip(P,Q)]
        except Exception as e: r['error']=repr(e)[:300]
        X=r.pop('cross',[]); r['cross_segs']=sum(map(len,X[0])) if X else 0; r['cross_same_rerun_lang']=[X[0]==x for x in X[1:3]]
        r['maxrss_mb']=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss//1048576
        open(R,'a').write(json.dumps(r,ensure_ascii=False)+'\n')
if __name__=='__main__': main(int(sys.argv[1]),int(sys.argv[2]))
