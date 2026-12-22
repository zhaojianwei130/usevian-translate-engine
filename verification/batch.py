import eng,json,sys,glob,os,resource,traceback,collections,shutil,re
import pymupdf
from pathlib import Path
N=4
def sub(src,a,b,out):
    d=pymupdf.open(src); n=pymupdf.open(); n.insert_pdf(d,from_page=a,to_page=min(b,d.page_count-1)); n.save(out); return n.page_count
def pagetexts(work):
    f=glob.glob(work+'/w/**/translate_tracking.json',recursive=True)
    d=json.load(open(f[0])); L=lambda k:[[p.get('input') for p in g['paragraph'] if p.get('input')] for g in d[k]]; pagetexts.cross=L('cross_page')+L('cross_column'); return L('page')
def pseudo(i,t,l):   # 保留占位符，其余换成等量中文，模拟译文
    parts=re.split(r"(\{v\d+\}|</?style[^>]*>)",t); return ''.join(p if k%2 else ('译'*max(1,len(p)//3) if p.strip() else p) for k,p in enumerate(parts))
def main():
    os.makedirs('run/b',exist_ok=True); done=set()
    if os.path.exists('res.jsonl'): done={json.loads(l)['f'] for l in open('res.jsonl')}
    for f in sorted(glob.glob('../cand/*.pdf'),key=os.path.getsize):
        nm=Path(f).stem
        if nm in done: continue
        r={'f':nm}
        try:
            pc=pymupdf.open(f).page_count; off=0 if pc<12 else 6
            li='zh' if nm.startswith('zh') else 'en'; lo='en' if li=='zh' else 'zh-CN'; lo2='ja'
            ch=f'run/b/{nm}.pdf'; n=sub(f,off,off+N-1,ch); r['pages']=n
            a,ra,w,c=eng.run(ch,'run/b/a',li,lo); A=a.calls; pa=pagetexts('run/b/a'); r.update(segs=len(A),wall=w,cpu=c,labels=dict(collections.Counter(l for _,l in A)))
            b,_,_,_=eng.run(ch,'run/b/b',li,lo); r['two_runs']=(A==b.calls)
            b,_,_,_=eng.run(ch,'run/b/b',li,lo2); r['other_lang']=(A==b.calls)
            if A!=b.calls: r['lang_diff']=[len(A),len(b.calls)]
            if n>1:
                k=min(2,n); b,_,_,_=eng.run(ch,'run/b/b',li,lo,pages=str(k)); 
                S=collections.Counter(t for t,_ in b.calls); P=collections.Counter(pa[k-1]); W=collections.Counter(t for t,_ in A)
                r['one_page']=(not (S-W)) and (not (P-S)); r['one_page_new']=sum((S-W).values()); r['one_page_n']=sum(S.values())
            if pc>=off+2*N:
                big='run/b/big.pdf'; sub(f,off,off+2*N-1,big); b,_,_,_=eng.run(big,'run/b/b',li,lo)
                W=collections.Counter(t for t,_ in b.calls); S=collections.Counter(t for t,_ in A); r['chunk_vs_whole_diff']=sum((S-W).values())
            b,rb,_,_=eng.run(ch,'run/b/p',li,lo,fn=pseudo); r['render_same']=(A==b.calls); r['render_pages']=pymupdf.open(rb.mono_pdf_path).page_count
            os.makedirs('run/out',exist_ok=True); shutil.copy(rb.mono_pdf_path,f'run/out/{nm}.mono.pdf'); shutil.copy(rb.dual_pdf_path,f'run/out/{nm}.dual.pdf')
        except Exception as e: r['error']=repr(e)[:300]
        r['maxrss_mb']=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss//1048576
        open('res.jsonl','a').write(json.dumps(r,ensure_ascii=False)+'\n'); print(json.dumps(r,ensure_ascii=False),flush=True)
if __name__=='__main__': main()
