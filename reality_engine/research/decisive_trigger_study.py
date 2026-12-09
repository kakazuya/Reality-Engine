"""Event study of "decisive information" triggers (Shivam, 9 Dec: the 2%-of-volume rule is a default;
a decisive trigger may justify buying the whole position at once).

For each trigger, each month-end signal date, the forward return of the triggered names from the NEXT
session's close over 5, 20 and 60 sessions, minus the equal-weight mean of ALL ELIGIBLE names on that date
(ADV20 >= Rs 50 lakh, price >= Rs 10). Report by period (2021-23, 2024-25). A first version used the mean of
every name (illiquid names included) as the benchmark and showed false negative excess for every trigger.
Read-only on the snapshot; writes one small CSV. Documented in docs/research/DECISIVE_INFORMATION_BREAK.md.
Run: PYTHONPATH=. python reality_engine/research/decisive_trigger_study.py
"""
import pandas as pd, numpy as np, duckdb
ins=pd.read_parquet('D:/RealityEngine/w3/features/insider_features_truth_2026-12-08.parquet',columns=['date','entity_id','buy_to_prior_holding_3m','cluster_buy_flag'])
ann=pd.read_parquet('D:/RealityEngine/w3/features/announcement_features_truth_2026-12-08.parquet',columns=['date','entity_id','order_value_to_mcap_3m_clip','order_win_n_3m'])
pan=pd.read_parquet('D:/RealityEngine/t260_v5/forward_panel.parquet',columns=['date','entity_id','pat_accel','q_pat_yoy','adv_20d','close'])
d=pan.merge(ins,on=['date','entity_id'],how='left').merge(ann,on=['date','entity_id'],how='left')
d['date']=pd.to_datetime(d['date']); d=d[(d.date>='2021-01-01')&(d.date<='2025-12-31')&(d.adv_20d>=5e6)&(d.close>=10)]
c=duckdb.connect('reality_engine/data/snapshots/truth_2026-12-08.duckdb',read_only=True)
px=c.execute("select entity_id,date,tr_close from px_daily where date>='2020-12-01' and tr_close is not null").df()
px['date']=pd.to_datetime(px['date'])
piv=px.pivot_table(index='date',columns='entity_id',values='tr_close')
pred=pd.read_parquet('D:/RealityEngine/forecaster/predictions.parquet',columns=['date','entity_id','pred_rev_4q','target_rev_4q'])
kn=pd.read_parquet('D:/RealityEngine/forecaster/panel_features.parquet',columns=['date','entity_id','known_date_4q'])
f=pred.merge(kn,on=['date','entity_id'],how='left').sort_values(['entity_id','date']); f['date']=pd.to_datetime(f['date'])
f['dpred']=f.groupby('entity_id')['pred_rev_4q'].diff(); f['err']=f.target_rev_4q-f.pred_rev_4q; f['kd']=pd.to_datetime(f.known_date_4q)
e=f.dropna(subset=['err','kd']); sig={}
for t in sorted(f.date.unique()):
    sub=e[e.kd<=t]; sig[t]=1.4826*np.median(np.abs(sub.err-np.median(sub.err))) if len(sub)>200 else np.nan
f['z']=f.dpred/f.date.map(sig)
d=d.merge(f[['date','entity_id','z']],on=['date','entity_id'],how='left')
trig={}
trig['forecast_jump_top2pct']=d.z>=d.z.quantile(0.98)
trig['forecast_jump_top10pct']=d.z>=d.z.quantile(0.90)
q=lambda s,p: s[s>0].quantile(p)
trig['insider_conviction_top1pct']=d.buy_to_prior_holding_3m>=q(d.buy_to_prior_holding_3m,0.99)
trig['insider_conviction_top5pct']=d.buy_to_prior_holding_3m>=q(d.buy_to_prior_holding_3m,0.95)
trig['insider_cluster_buy']=d.cluster_buy_flag==True
trig['order_value_ge_5pct_mcap']=d.order_value_to_mcap_3m_clip>=0.05
trig['order_value_ge_10pct_mcap']=d.order_value_to_mcap_3m_clip>=0.10
trig['order_value_ge_25pct_mcap']=d.order_value_to_mcap_3m_clip>=0.25
trig['profit_accel_top1pct']=d.pat_accel>=d.pat_accel.quantile(0.99)
res=[]
for h in (5,20,60):
    fwd=piv.shift(-h)/piv.shift(-1)-1
    for name,mask in trig.items():
        g=d[mask.fillna(False)]
        for dt,gg in g.groupby('date'):
            if dt not in fwd.index: continue
            elig=d[d.date==dt].entity_id
            bench=fwd.loc[dt].reindex(elig).dropna().mean()
            rr=fwd.loc[dt].reindex(gg.entity_id).dropna()
            if len(rr): res.append((name,h,dt,len(rr),rr.mean()-bench))
r=pd.DataFrame(res,columns=['trigger','h','date','n','excess'])
r['period']=np.where(r.date<'2024-01-01','2021-23','2024-25')
out=r.groupby(['trigger','h','period']).apply(lambda g: pd.Series({'events':g.n.sum(),'mean_excess_pct':100*np.average(g.excess,weights=g.n),'month_hit':(g.excess>0).mean()})).round(3)
pd.set_option('display.width',200); print(out.to_string())
out.to_csv('D:/RealityEngine/w3/specs/decisive_trigger_study.csv')
