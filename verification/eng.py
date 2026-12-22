# 引擎验证用的适配器（AGPL-3.0，随引擎仓库公开；不得进入闭源仓库）
import os,sys,json,re,time,hashlib,shutil,threading,logging
from pathlib import Path
logging.disable(logging.WARNING)
import babeldoc.format.pdf.high_level as hl
from babeldoc.format.pdf.translation_config import TranslationConfig,WatermarkOutputMode
from babeldoc.translator.translator import BaseTranslator,set_translate_rate_limiter
from babeldoc.docvision.doclayout import DocLayoutModel
set_translate_rate_limiter(100000)
MARK='## Here is the input:\n\n'
class T(BaseTranslator):
    name='collect'; model='none'
    def __init__(s,li,lo,fn=None,llm=True):
        super().__init__(li,lo,True); s.calls=[]; s.single=[]; s.fn=fn or (lambda i,t,l:t); s.llm=llm; s.lock=threading.Lock(); s.i=0
    def do_translate(s,text,rate_limit_params=None):
        with s.lock: s.calls.append((text,None)); s.i+=1; return s.fn(s.i-1,text,None)
    def do_llm_translate(s,text,rate_limit_params=None):
        if not s.llm: raise NotImplementedError
        if text is None: return None
        with s.lock:
            if MARK not in text:
                src=text.rsplit('\n',1)[-1]; s.single.append(src); return s.fn(-1,src,None)
            out=[]
            for it in json.loads(text.split(MARK)[-1]):
                s.calls.append((it['input'],it.get('layout_label')))
                out.append({'id':it['id'],'output':s.fn(s.i,it['input'],it.get('layout_label'))}); s.i+=1
            return json.dumps(out,ensure_ascii=False)
    def get_formular_placeholder(s,i): return '{v'+str(i)+'}'
    def get_rich_text_left_placeholder(s,i): return f"<style id='{i}'>"
    def get_rich_text_right_placeholder(s,i): return '</style>'
_m=None
def model():
    global _m
    if _m is None: _m=DocLayoutModel.load_onnx()
    return _m
def run(pdf,work,li='en',lo='zh-CN',fn=None,llm=True,**kw):
    w=Path(work); shutil.rmtree(w,ignore_errors=True); (w/'o').mkdir(parents=True); (w/'w').mkdir()
    t=T(li,lo,fn,llm); a=dict(auto_extract_glossary=False,min_text_length=1,pool_max_workers=1,qps=100000,
        watermark_output_mode=WatermarkOutputMode.NoWatermark,disable_same_text_fallback=True,save_auto_extracted_glossary=False,ocr_mode='off',use_rich_pbar=False)
    a.update(kw)
    c=TranslationConfig(t,str(pdf),li,lo,model(),output_dir=str(w/'o'),working_dir=str(w/'w'),**a)
    t0=time.time(); c0=time.process_time(); r=hl.translate(c); 
    return t,r,round(time.time()-t0,1),round(time.process_time()-c0,1)
