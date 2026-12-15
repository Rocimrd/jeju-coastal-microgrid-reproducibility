"""24-hour code-path tests only. Not manuscript evidence and not a 2025 annual result."""
import model as m
from model import np,pd,json,time

def main():
    orig=m.profiles
    m.profiles=lambda c:{k:v[:24].copy() for k,v in orig(c).items()}
    records=[]
    def run(name,mm,kind='economic'):
        t=time.monotonic();x,o=m.solve(mm,mm.obj(kind),'highs',20);assert o['solver_status']=='OPTIMAL' and m.residual(mm,x)['pass_'],(name,o)
        if mm.idx:assert max(m.physical(mm,x).values())<1e-5
        records.append(dict(test=name,objective=o['incumbent'],backend='SciPy HiGHS 24h code-only',variables=mm.n,rows=mm.A.shape[0],integer=int(mm.integer.sum()),runtime=time.monotonic()-t,residual=m.residual(mm,x)))
        print(name,'PASS',flush=True);return x,o
    a=m.build(m.L,'C1');x,o=run('core C1',a);b=m.build(m.L,'C2');y,q=run('core C2',b);k=np.array([y[b.idx[z]][0] for z in m.KS]);c=m.build(m.L,'C3',fixed=k);run('core C3',c)
    # Original and relaxed RO formulation must be identical when alpha=delta=0,U=1.
    zz,ro=run('RO relax recovery',m.build(m.L,'C1',ro_case='RELAX'));assert abs(ro['incumbent']-o['incumbent'])<.01
    for v in ['O1','O2','O3','O4']:run('RO '+v,m.build(m.L,'C1',ro_case=v))
    for name,kw in [('tank',{'tank_price':320}),('PCC',{'pcc':2}),('DG',{'dg_curve':True}),('BESS',{'bess_eta':np.sqrt(.85)}),('EL',{'el':55})]:run('S '+name,m.build(m.L,'C1',**kw))
    run('E min',a.with_rows([(a.economic,-np.inf,o['incumbent']*1.001)]),'minro');run('E max',a.with_rows([(a.economic,-np.inf,o['incumbent']*1.001)]),'maxro')
    pair=m.common(a,b,o['incumbent']*1.1,q['incumbent']*1.1);xx,res=m.solve(pair,np.zeros(pair.n),'highs',20);assert res['solver_status']=='OPTIMAL' and m.residual(pair,xx)['pass_'];assert abs(xx[a.idx['K_RO']][0]-xx[a.n+b.idx['K_RO']][0])<1e-5;records.append(dict(test='E common',objective=0,backend='SciPy HiGHS 24h code-only',variables=pair.n,rows=pair.A.shape[0],runtime=res['runtime_s'],residual=m.residual(pair,xx)));print('E common PASS')
    # lexicographic chain on fixed capacity
    yy,r=run('P water first',c,'water');cc=c.with_rows([(c.obj('water'),-np.inf,r['incumbent']+.001)]);yy,r2=run('P hydrogen second',cc,'hydrogen');ccc=cc.with_rows([(c.obj('hydrogen'),-np.inf,r2['incumbent']+.001)]);run('P final cost',ccc,'syscost')
    # Use feasible C1 fixed vector for augmentation code path; do not claim actual recovery.
    hard_model=m.build(m.L,'C1',hard=True);hx,ho=run('hard C1 witness',hard_model);fixed=np.array([hx[hard_model.idx[z]][0] for z in m.KS]);fixed[4]=max(fixed[4],1e-6);fixed[5]=max(fixed[5],1e-6)
    # avoid raising tank min into impossible 24 h for testing; relax to a known feasible portfolio in smoke only
    for v in ['tank-only','ro-only','equal','independent']:run('M '+v,m.build(m.L,'C3',fixed=fixed,hard=True,augment=v),'syscost')
    (m.ROOT/'evidence'/'smoke_variants.json').write_text(json.dumps(records,indent=2));print(len(records),'smoke tests PASS')
if __name__=='__main__':main()
