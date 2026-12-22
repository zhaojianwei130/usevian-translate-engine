import eng
Z={
"{v1}A. Sample,":"{v1}A. Sample, “An invented article on seal rings,” <style id='2'>Journal of Test Documents</style>, vol. 3, pp. 10–18, 2020.",
"{v1}B. Sample,":"{v1}B. Sample, <style id='2'>A Made-up Handbook of Pumps</style>, 2nd ed. Example Press, 2018.",
"Table 1 lists":"表 1 列出了计算结果。运行 8,000 小时后，效率下降 3.8 个百分点，且大部分损失发生在间隙超过 0.45 mm 之后。",
"<style id='1'>Warning":"<style id='1'>警告：</style>打开泵壳前，请先断开电源并泄压。",
"Self-made":"自制测试样本 · 并非真实研究","Vol. 1":"第 1 卷第 1 期",
"Seal Wear":"小型离心泵的密封环磨损：版面测试示例","Sample Author":"示例作者 A、示例作者 B",
"<style id='1'>Abstract":"<style id='1'>摘要。</style>本文为测试文档翻译而编写，所有数据均为虚构。文中介绍<style id='3'>密封环</style>如何随时间磨损，给出一个简单模型，并列出虚构泵型 <style id='5'>QX-200</style> 的维护周期。",
"A centrifugal":"离心泵依靠泵壳内旋转的叶轮输送液体。密封环用来限制高压侧与低压侧之间的泄漏。随着密封环磨损，间隙变大，<style id='1'>容积效率</style>随之下降。首次启动前必须灌泵；干转超过 30 秒可能损坏密封。",
"We use three":"全文使用三个术语。<style id='1'>间隙</style>指密封环处的径向间隙。<style id='3'>工况点</style>指泵正常运行时的流量和扬程。<style id='5'>检修周期</style>指两次计划检查之间的时间。{v7}",
"We assume":"假设间隙随运行时间线性增大：",
"where {v1}":"其中 {v1} 为初始间隙，{v2} 为磨损率。泄漏流量由压差 {v3} 决定：",
"Here {v1}":"式中 {v1} 为密封环直径，{v2} 为密度，{v3} 为损失系数。当 {v4} mm/1,000 小时时，间隙约在 6,250 小时后增大一倍。",
"Table 1. Cal":"表 1　QX-200 型泵的磨损与效率计算值","Figure 1.":"图 1　间隙随运行时间增大",
"Check the seal":"每 500 小时检查一次密封环。间隙超过 0.45 mm 时更换密封环。按对角顺序将四个泵壳螺栓拧紧至 25 N·m。将结果记入 <style id='1'>MF-07</style> 表，并发送至 service@example.com。",
"A linear wear":"对小型泵来说，线性磨损模型足以用来安排检查。液体含固体颗粒时，磨损率可能升至二到五倍，应缩短检修周期。后续工作应将模型与实测数据对比。",
"<style id='1'>1</style>":"<style id='1'>1</style> 计划检查不包括故障后的维修。",
"1. Intro":"1. 引言","2. Model":"2. 模型","3. Results":"3. 结果","4. Main":"4. 维护","5. Concl":"5. 结论","References":"参考文献",
"Running time":"运行时间","(h)":"（小时）","Clearance":"间隙","Leakage":"泄漏量","Efficiency":"效率","Recommended":"建议上限","Replace the":"更换","ring":"密封环","Inspection":"检查上限"}
miss=[]
def f(i,t,l):
    for k,v in Z.items():
        if t.startswith(k): return v
    miss.append(t); return t
if __name__=='__main__':
    import pymupdf
    import sys; kw={'split_short_lines':True,'short_line_split_factor':0.8} if len(sys.argv)>1 else {}
    t,r,w,c=eng.run('../cand/en-self-made.pdf','run/z'+''.join(sys.argv[1:]),fn=f,**kw); print('段数',len(t.calls),'单段',t.single)
    print(w,c,'未配译文',miss)
    for n,p in (('m',r.mono_pdf_path),('d',r.dual_pdf_path)):
        d=pymupdf.open(p); d[0].get_pixmap(dpi=110 if n=='m' else 75).save('run/z'+''.join(sys.argv[1:])+'_'+n+'.png'); print(n,d.page_count,d[0].rect)
    x=pymupdf.open(r.mono_pdf_path)[0].get_text()
    print('部首字符',sum('\u2e80'<=ch<='\u2fdf' for ch in x),'可搜到密封环','密封环' in x)
