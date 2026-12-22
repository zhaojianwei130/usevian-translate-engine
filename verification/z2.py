# 中译英回填：自制中文样本的人工英文译文
import eng,sys
Z=[("表 1 给出","Table 1 lists the calculated values. After 3,000 hours of operation, the overall heat transfer coefficient has dropped by {v1}.{v2}%, which exceeds the {v3}% limit for cleaning."),
("{v1}. 每 500","{v1}. Record the inlet and outlet temperatures every 500 hours. {v2}. Schedule cleaning when the coefficient has dropped by more than {v3}%. {v4}. Disconnect the power and release the pressure before cleaning."),
("自制测试","Self-made test sample · All data are invented"),("第 1 卷","Vol. 1, No. 1"),("小型换热器","A Simplified Estimate of Fouling in Small Heat Exchangers"),("示例作者甲","Sample Author A, Sample Author B"),
("<style id='1'>摘要","<style id='1'>Abstract.</style> This document was written to test document translation, and all of its data are invented. It gives a simplified formula for how <style id='3'>fouling resistance</style> changes with running time and lists the cleaning interval of the fictional model HX-30."),
("引","Introduction"),("换热器长期","After long operation, calcium and magnesium ions in the water form scale on the tube walls and reduce heat transfer. Cleaning too early wastes labour, while cleaning too late raises energy use. This article uses a linear model to estimate a suitable cleaning time."),
("模","Model"),("设清洁","Let the overall heat transfer coefficient of the clean exchanger be {v1} and the fouling resistance be {v2}. The coefficient after fouling is then:"),("假设污垢","Assume that fouling resistance is proportional to running time:"),("其中 {v1}","where {v1} is the fouling rate."),
("结<style id='1'>果","Results"),("结<style id='1'>论","Conclusion"),("参","References"),("表 1 HX","Table 1. Calculated fouling results for model HX-30"),("维","Maintenance"),("线性模型","The linear model suits small equipment with stable water quality. Where water quality varies widely, correct the fouling rate with measured data."),
("运","Running time"),("时<style","(h)"),("污","Fouling resistance"),("<style id='1'>传","Heat transfer coefficient")]
def f(i,t,l):
    for k,v in Z:
        if t.startswith(k): return v
    return t
if __name__=='__main__':
    import pymupdf
    t,r,w,c=eng.run('../cand/zh-self-made.pdf','run/z2','zh','en',fn=f); d=pymupdf.open(r.dual_pdf_path); d[0].get_pixmap(dpi=95).save('run/z2.png'); print(w,c,len(t.single))
