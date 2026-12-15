"""Independent post-processing: archived and returned optima, no new solves."""
from model import *
import sys
records=[]
for case,prefix in [(L,'base'),(H,'high_coupling')]:
    for form,suffix in [('C1','full_coupled'),('C2','decoupled_sizing'),('C3','fixed_capacity_re_evaluation')]:
        a=pd.read_csv(ROOT/'archive'/f'{prefix}_{suffix}.csv')
        k=cap(case,'C2' if form=='C3' else form);m=build(case,form,fixed=k if form=='C3' else None);xa=witness_from_dispatch(m,a,k)
        result=ROOT/'results'/f'REPLAY__{case}__base__{form}__economic';x=np.load(result/'attempt1'/'solution.npz',allow_pickle=False)['x'];s1=summarize(m,xa);s2=summarize(m,x)
        assert residual(m,xa)['pass_'] and residual(m,x)['pass_']
        assert abs(s2['economic_objective']-s1['economic_objective'])<.001
        d=x[m.idx['Pgout']]-xa[m.idx['Pgout']];zero=np.abs(m.d['sell'])<1e-12
        wa=xa[m.idx['Wsh']];wb=x[m.idx['Wsh']];old=wa>1e-5;new=wb>1e-5
        records.append(dict(case=case,form=form,archive_residual=residual(m,xa),return_residual=residual(m,x),archive_shortage_hours=int(old.sum()),return_shortage_hours=int(new.sum()),common_shortage_hours=int((old&new).sum()),archive_only_shortage_hours=int((old&~new).sum()),return_only_shortage_hours=int((~old&new).sum()),min_return_only_shortage=float(wb[~old&new].min()) if (~old&new).any() else None,water_shortage_archive=s1['water_shortage'],water_shortage_return=s2['water_shortage'],export_change_MWh=float(d.sum()),export_change_zero_price_MWh=float(d[zero].sum()),export_change_nonzero_price_MWh=float(d[~zero].sum()),export_payment_change_USD=float(m.d['sell']@d),cost_deltas={name:s2[name]-s1[name] for name in ['annual_capex','fixed_om','net_grid','diesel','variable_om','carbon','water_penalty','hydrogen_penalty','economic_objective']}))
if len(sys.argv)>1:pathlib.Path(sys.argv[1]).write_text(json.dumps(records,indent=2,allow_nan=False),encoding='utf-8')
else:print(json.dumps(records,indent=2,allow_nan=False))
