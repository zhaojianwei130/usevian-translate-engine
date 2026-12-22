import eng,json,glob,sys,re,collections
def track(w): return json.load(open(glob.glob(w+'/w/**/translate_tracking.json',recursive=True)[0]))
def groups(g): return {k:[[p.get('input') for p in x['paragraph'] if p.get('input')] for x in g[k]] for k in ('cross_page','cross_column','page')}
class P(eng.T):
    # 第二遍：按「批内连续文本」定位到段位置，再取该位置的译文
    def setup(s,G,tr):
        s.seq=[(k,i,x) for k in ('cross_page','cross_column','page') for i,x in enumerate(G[k])]; s.used=set(); s.pend=collections.defaultdict(list); s.miss=[]; s.tr=tr; s.amb=0; s.lost=0; s.n=0
        return s
    def do_llm_translate(s,text,rate_limit_params=None):
        if text is None: return None
        with s.lock:
            if eng.MARK not in text:
                src=text.rsplit('\n',1)[-1]; s.single.append(src); q=s.pend.get(src)
                if not q: s.miss.append(src); return src
                return s.tr(q.pop(0),src)
            it=json.loads(text.split(eng.MARK)[-1]); T=[x['input'] for x in it]; s.n+=len(T); hits=[]
            for k,i,x in s.seq:
                for j in range(len(x)-len(T)+1):
                    if x[j:j+len(T)]==T and not any((k,i,j+q) in s.used for q in range(len(T))): hits.append((k,i,j))
            if not hits: s.lost+=len(T); return json.dumps([{'id':a['id'],'output':a['input']} for a in it])
            s.amb+=len(hits)>1; k,i,j=hits[0]; out=[]
            for q,a in enumerate(it): s.pend[a['input'].strip()].append((k,i,j+q)); s.used.add((k,i,j+q)); out.append({'id':a['id'],'output':s.tr((k,i,j+q),a['input'])})
            return json.dumps(out,ensure_ascii=False)
def uniq(key,t):
    from batch import pseudo
    k,i,j=key; return '甲乙丙'[('cross_page','cross_column','page').index(k)]+f'{i}之{j}号'+pseudo(0,t,None)
if __name__=='__main__':
    for f in sys.argv[1:]:
        li='zh' if f.startswith('zh') else 'en'; lo='en' if li=='zh' else 'zh-CN'
        import pymupdf,os
        from batch import sub
        src='run/pos_'+f+'.pdf'; sub('../cand/'+f+'.pdf',*( (0,3) if pymupdf.open('../cand/'+f+'.pdf').page_count<12 else (6,9)),src)
        t,r,w,c=eng.run(src,'run/p1'+f,li,lo,no_dual=True); G=groups(track('run/p1'+f))
        class Q(P): 
            def __init__(s,a,b,fn,llm): super().__init__(a,b,fn,llm); s.setup(G,uniq); s.fn=lambda i,t,l:t
        old=eng.T; eng.T=Q; t2,r,w,c=eng.run(src,'run/p2'+f,li,lo,no_dual=True); eng.T=old
        g=track('run/p2'+f); ok=bad=ov=0; cross={x for k in('cross_page','cross_column') for z in G[k] for x in z}; ex=[]
        for k in ('cross_page','cross_column','page'):
          for i,x in enumerate(g[k]):
            for j,p in enumerate([p for p in x['paragraph'] if p.get('input')]):
                if re.sub(r'\s','',p.get('output') or '')==re.sub(r'\s','',uniq((k,i,j),p['input'])): ok+=1; ov+=(k!='page')
                else: bad+=1; ex.append((k,p['input'][:50],(p.get('output') or '')[:50]))
        dup=sum(v for v in collections.Counter(a for x in G['page'] for a in x).values() if v>1)
        print(json.dumps(dict(f=f,切段相同=(G==groups(g)),回调段=t2.n,页面段=sum(map(len,G['page'])),原文重复的段=dup,放对=ok,跨栏跨页段=ov,没放对=bad,有歧义批=t2.amb,找不到=t2.lost,单段回退=len(t2.single),回退找不到=len(t2.miss),例=ex[:3]),ensure_ascii=False),flush=True)
