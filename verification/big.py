import eng,sys,resource,pymupdf
from batch import sub,pseudo
if __name__=='__main__':
    f,n=sys.argv[1],int(sys.argv[2]); li='zh' if f.startswith('zh') else 'en'; lo='en' if li=='zh' else 'zh-CN'
    src=f'run/big_{f}_{n}.pdf'; sub('../cand/'+f+'.pdf',6,5+n,src)
    t,r,w,c=eng.run(src,f'run/bg{f}{n}',li,lo,no_dual=True); print(f,n,'页 提取',w,c,'段',len(t.calls),'峰值MB',resource.getrusage(resource.RUSAGE_SELF).ru_maxrss//1048576,flush=True)
    t,r,w,c=eng.run(src,f'run/bg{f}{n}',li,lo,fn=pseudo,use_alternating_pages_dual=True,dual_translate_first=True); print('  回填+交替双语',w,c,'双语页数',pymupdf.open(r.dual_pdf_path).page_count,'峰值MB',resource.getrusage(resource.RUSAGE_SELF).ru_maxrss//1048576)
