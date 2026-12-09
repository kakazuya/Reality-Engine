"""Family-wise multiple-testing report for the W3 factor loop (Shivam, 9 Dec ruling, OBJECTIVE section 7 item 5).

Families = information sources (insider, forecast, growth/PEAD, value, momentum, quality, flows/ownership,
size/vol controls, events, combinations); baselines (random books) are excluded. Within a family the best
trial's one-sided Newey-West p-value (excess over the strongest index, prove window, from the ledger) is
adjusted for the number of variants in the family (Sidak), then Benjamini-Hochberg is applied across
families. The strict all-trials number (best p, Bonferroni over every trial) is printed beside it.
Read-only on the ledger and the post-mortems; writes one small CSV. Docs: docs/research/MULTIPLE_TESTING.md.
Run: PYTHONPATH=. python reality_engine/research/family_multiple_testing.py
"""
import re,glob,os,sys,json
import pandas as pd, numpy as np
sys.path.insert(0,'.')
FAM={}
def fam_of(col):
    c=col
    if c.startswith('rand_'): return 'baseline'
    if any(c.startswith(x) for x in ('buy_to_prior','days_since_last_buy','insider_','nonprom_','promoter_net','n_buyers','cluster_buy','esop','pledge','nonmarket')): return 'insider'
    if c.startswith(('score_','pred_')): return 'forecast'
    if c in ('ttm_pat_yoy','q_pat_yoy','ttm_rev_yoy','pat_accel','implied_pat_growth'): return 'growth_pead'
    if c in ('earnings_yield_recurring','fwd_value_rank','fwd_ey_1y_secz'): return 'value'
    if c in ('mom_12_1','reversal_1m'): return 'momentum'
    if c in ('roe','ocf_to_pat','op_margin','op_margin_chg'): return 'quality'
    if c in ('delivery_3m','promoter_chg_4q','promoter_chg_1q'): return 'flows_ownership'
    if c in ('vol_12m','size','mcap','adv_20d'): return 'size_vol_control'
    if c.startswith(('order_','days_since_last_order','capex','fundraise','adverse')): return 'events'
    return 'other'
rows=[]
t=pd.read_csv('D:/RealityEngine/backtest_ledger/trials.csv')
t=t[t.book.astype(str).str.startswith('W3-')&(t.phase=='prove')&(t.status=='ok')]
for f in sorted(glob.glob('tasks/backtests/postmortems/W3-*.md')):
    tid=os.path.basename(f)[:-3]
    s=open(f,encoding='utf-8').read()
    m=re.search(r'- Score: \[(.*?)\]; n_stocks',s)
    if not m: m=re.search(r'Sleeves?[^\n]*',s)
    cols=re.findall(r"\('([a-z0-9_]+)'",m.group(1)) if m else []
    if not cols: 
        cols=re.findall(r"'([a-z0-9_]+)', -?1",s[:2000])
    fams=sorted({fam_of(c) for c in cols}) or ['sleeves/other']
    fam=fams[0] if len(fams)==1 else 'combination'
    rows.append((tid,fam,cols))
fm=pd.DataFrame(rows,columns=['book','family','cols'])
d=t.merge(fm,on='book')
d['p']=pd.to_numeric(d.p_value,errors='coerce')
res=[]
for fam,g in d.groupby('family'):
    if fam=='baseline': continue
    pmin=g.p.min(); n=len(g)
    sid=1-(1-pmin)**n
    res.append((fam,n,pmin,sid,g.loc[g.p.idxmin(),'book']))
r=pd.DataFrame(res,columns=['family','n_variants','p_min','p_sidak_family','best_trial']).sort_values('p_sidak_family')
m=len(r)
r['rank']=range(1,m+1)
r['bh_threshold_q05']=0.05*r['rank']/m
r['bh_q']=np.minimum.accumulate((r.p_sidak_family*m/r['rank'])[::-1])[::-1].clip(upper=1)
print(r.to_string(index=False))
print('families',m,'trials',len(d))
# strict all-trials
n_all=len(d); pm=d.p.min()
print('strict: best p',pm,'trial',d.loc[d.p.idxmin(),'book'],'bonferroni p',min(1,pm*n_all))
r.to_csv('D:/RealityEngine/w3/specs/family_bh.csv',index=False)
