"""R3E: short separate waves; strict epsilon tests, bounded O1 economic sensitivity.
R3D model, run_r3.py and pilot.py remain unchanged. No prior completed trial is rerun.
"""
from __future__ import annotations
import argparse,csv,json,math,os,sys,time,traceback,zipfile
from pathlib import Path
import numpy as np
import model as m
import run_r3 as r
import run_r3d_pilot as d
ROOT=m.ROOT; OUT=ROOT/'results_r3e'
AUDIT=ROOT/'evidence'/'R3E_R3D_AUDIT.json'
OLD=d.load(AUDIT)
FAST=d.E2+d.TANK+d.PCC
RO=[k for k in d.RO if d.REG[k]['form']!='C1']
WAVES={'FAST':FAST,'RO':RO}
ALL=FAST+RO
GOOD={'NEW_CERTIFIED','GAP_CERTIFIED_1E4','PROVEN_FEASIBLE','PROVEN_INFEASIBLE','ANALYTICAL_INFEASIBLE'}
assert len(ALL)==15 and len(set(ALL))==15
assert not set(ALL)&(d.PROTECTED|set(OLD['accepted_registration_ids']))
assert not set(ALL)&set(d.E1+d.COMMON+[d.RO[0]])

def verify():
    d.verify()
    rows=list(csv.DictReader((ROOT/'R3E_SHA256.csv').open(encoding='utf-8-sig')))
    assert len(rows)==len({q['path'] for q in rows})
    for q in rows:
        p=ROOT/q['path'];assert p.is_file() and p.stat().st_size==int(q['bytes']) and d.sha(p)==q['sha256'],p
    p=ROOT/'evidence'/'ORIGINAL_R3D_RETURN.zip'
    assert d.sha(p)==OLD['return_sha256']
    assert len(OLD['vector_checks'])==9 and len(OLD['accepted_registration_ids'])==6
    with zipfile.ZipFile(p) as z:
        assert z.testzip() is None
        rr=json.loads(z.read('RETURN_MANIFEST.json'))
        for q in rr['files']:
            import hashlib
            a=z.read(q['path']);assert len(a)==q['bytes'] and hashlib.sha256(a).hexdigest()==q['sha256']
    print('R3E manifest',len(rows),'PASS; retained 218+6 registrations and O1 C1 bounded witness; no prior certified solve repeats.',flush=True)
    return len(rows)

def result(k):
    p=OUT/k/'result.json';return d.load(p) if p.is_file() else {}

def get_dep(j):
    if not j.get('derived_C2'):return None,None
    ck=next(k for k in ALL if d.REG[k]['group']==j['group'] and d.REG[k]['variant']==j['variant'] and d.REG[k]['case']==j['case'] and d.REG[k]['form']=='C2')
    q=result(ck)
    acceptable={'NEW_CERTIFIED','GAP_CERTIFIED_1E4'} if j['group']=='S_RO' else {'NEW_CERTIFIED'}
    if q.get('classification') not in acceptable: return ck,None
    if not q.get('attempt_path'):raise RuntimeError('missing dependency attempt')
    attempt=OUT/q['attempt_path'];v=attempt/'solution.npz'
    if not v.is_file() or d.sha(v)!=q.get('solution_sha256'): raise RuntimeError('dependency vector hash mismatch')
    if d.load(attempt/'supervisor.json')['status']!='EXIT_OK': raise RuntimeError('dependency incomplete')
    with np.load(v,allow_pickle=False) as n: x=n['x']
    b=d.create_model(d.REG[ck])
    assert m.residual(b,x)['pass_'] and max(m.physical(b,x).values())<=1e-5
    ks=np.array([x[b.idx[name][0]] for name in m.KS])
    assert np.max(abs(ks-np.array([q['summary'][name] for name in m.KS])))<=1e-8
    return ck,ks

def check_candidate(j,b,x,o,caps):
    val=d.precise(b.obj(j['objective']),x)
    rr=m.residual(b,x);phy=m.physical(b,x)
    err=abs(val-o['solver_reported_objective'])
    exc=d.exact_excess(b.economic,x,caps['C_U']) if caps else None
    ok=bool(rr['pass_'] and max(phy.values())<=1e-5 and phy.get('fixed_capacity_violation',0)<=1e-6
        and err<=max(.01,1e-9*abs(val)) and (exc is None or exc<=1e-5))
    if j.get('hard'):
        ok=ok and all(float(np.maximum(x[b.idx[col]],0).sum())<=.001 and float(np.max(x[b.idx[col]]))<=1e-6 for col in ('Wsh','Hsh'))
    o.update({'residual':rr,'physical_residual':phy,'precise_incumbent':val,'precise_objective_error':err})
    if exc is not None:o['economic_cap_exact_excess_USD']=exc
    lb=o.get('best_bound')
    if lb is not None:
        safe_lb=min(float(lb),val)-.001
        # Conservative cost relative to lower bound; not a declaration of exact optimality.
        o['conservative_gap_fraction']=((val-safe_lb)/safe_lb if val>0 and safe_lb>0 else None)
    if not ok:return 'UNRESOLVED'
    if j['objective']=='feasible': return 'PROVEN_FEASIBLE'
    if lb is not None and o['solver_status']=='OPTIMAL' and abs(val-lb)<=max(1e-6,abs(val)*1e-6)+1e-7:
        return 'NEW_CERTIFIED'
    if j['group']=='S_RO' and j['objective']=='economic' and o.get('conservative_gap_fraction') is not None and o['conservative_gap_fraction']<=1e-4:
        return 'GAP_CERTIFIED_1E4'
    return 'NEW_INCUMBENT_ONLY'

def worker(k,folder,limit):
    j=d.REG[k];ck,ks=get_dep(j)
    if ck and ks is None:raise RuntimeError('dependency not certified')
    b=d.create_model(j,ks);mm=b;caps=None
    if 'eps' in j:
        caps=r.cap_bounds(j['case'],j['form'],j['eps'])
        mm=b.with_rows([(b.economic,-np.inf,caps['C_U'])])
    # A 0.009% solver target is used ONLY for O1 economic comparisons;
    # acceptance is a checked 0.01% conservative objective-gap certificate.
    gap=9e-5 if j['group']=='S_RO' and j['objective']=='economic' else 1e-6
    folder.mkdir(parents=True,exist_ok=True)
    x,o=m.solve(mm,mm.obj(j['objective']),backend='cplex',limit=limit,gap=gap,absgap=1e-6,log=folder/'solver.log')
    assert o['version'].startswith('22.1.2')
    o['solver_sparse_residual']=o.get('residual')
    cl='UNRESOLVED'
    if x is not None:cl=check_candidate(j,b,x,o,caps)
    elif o['solver_status']=='PROVEN_INFEASIBLE':
        cl='PROVEN_INFEASIBLE' if j['objective']=='feasible' else 'UNEXPECTED_INFEASIBLE_HOLD'
    o['classification']=cl
    extra={'job':j,'parent_registration':k,'caps':caps,'dependency':ck,'dependency_capacities':None if ks is None else ks.tolist(),
           'solver_model_sha256':d.sha(ROOT/'src/model.py'),'R3E_runner_sha256':d.sha(Path(__file__))}
    out=m.save(folder,mm,x,o,j['objective'],extra)
    if x is not None:
        out['solution_sha256']=d.sha(folder/'solution.npz')
        d.atomic(folder/'result.json',out)
    print('CASE_END',cl,'U',o.get('precise_incumbent',o['incumbent']),'LB',o['best_bound'],'gap',o['relative_gap'],'sec',o['runtime_s'],flush=True)

def analytic_hard(j,ks):
    # Sufficient non-wrapping overload certificate with relaxed power and FC=0.
    # Positive lower bound certifies impossible even with maximum storage margin.
    if j['form']!='C3' or j['objective']!='feasible':return None
    b=d.create_model(j,ks);rho=float(m.P0['electrolyzer']['rho_EL_m3_per_kgH2'])
    q=b.d['water']+rho*b.d['hydrogen']-ks[4]
    s=np.r_[0,np.cumsum(q,dtype=np.float64)]
    i=0;best=0.;pair=(0,0)
    for k in range(1,len(s)):
        if s[k]-s[i]>best:best=float(s[k]-s[i]);pair=(i,k)
        if s[k]<s[i]:i=k
    w=m.P0['water_tank'];h=m.P0['h2_tank']
    margin=(w['level_max']-w['level_min'])*ks[5]+rho*(h['level_max']-h['level_min'])*ks[7]
    # use conservative 0.01 m3 guard, and re-evaluate chosen interval via fsum.
    exact=math.fsum(float(x) for x in q[pair[0]:pair[1]])-margin
    if exact>.01:
        return {'classification':'ANALYTICAL_INFEASIBLE','job':j,'fixed_capacities':ks.tolist(),'interval_0based_halfopen':list(pair),
                'cumulative_overload_m3':exact+margin,'storage_margin_m3':margin,'unserved_water_equiv_lower_bound_m3':exact-.01,
                'guard_m3':.01,'reason':'necessary combined water/H2 stock balance violated even with relaxed electric power and zero FC consumption'}
    return None

def ledger():
    OUT.mkdir(exist_ok=True);rows=[]
    for k in ALL:
        q=result(k);j=d.REG[k];cl=q.get('classification','NOT_RUN')
        rows.append(dict(job_id=k,group=j['group'],case=j['case'],form=j['form'],classification=cl,accepted=cl in GOOD,
                         solver_status=q.get('solver_status'),incumbent=q.get('precise_incumbent'),best_bound=q.get('best_bound'),
                         relative_gap=q.get('relative_gap'),conservative_gap_fraction=q.get('conservative_gap_fraction'),runtime_s=q.get('runtime_s')))
    tmp=OUT/'LEDGER.tmp'
    with tmp.open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
    tmp.replace(OUT/'LEDGER.csv')
    n=sum(q['accepted'] for q in rows)
    d.atomic(OUT/'STATUS.json',dict(registered=len(rows),accepted=n,not_run=sum(q['classification']=='NOT_RUN' for q in rows),
             retained_strict=224,retained_O1_C1='bounded witness only; 1e-6 not met',status='RETURN_FOR_REVIEW' if n==len(rows) else 'PARTIAL_HOLD'))
    return n

def run_wave(wave,budget,retry):
    import cplex
    c=cplex.Cplex();ver=c.get_version();c.end();assert ver.startswith('22.1.2')
    start=time.monotonic();deadline=start+60*budget
    jobs=WAVES[wave]
    print('CPLEX',ver,'wave',wave,'registered',len(jobs),'budget',budget,'minutes, no automatic retry',flush=True)
    try:
        for i,k in enumerate(jobs,1):
            j=d.REG[k];q=result(k);cl=q.get('classification','NOT_RUN')
            if cl in GOOD or (q and not retry and cl!='DEPENDENCY_HOLD'):
                print('SKIP',k,cl,flush=True);continue
            ck,ks=get_dep(j)
            if ck and ks is None:
                d.atomic(OUT/k/'result.json',{'classification':'DEPENDENCY_HOLD','job':j,'dependency':ck});continue
            if ks is not None:
                proof=analytic_hard(j,ks)
                if proof:
                    proof['dependency']=ck;d.atomic(OUT/k/'result.json',proof);print('CASE_END',k,'ANALYTICAL_INFEASIBLE',flush=True);ledger();continue
            limit=900 if wave=='RO' else 600
            wall=limit+180
            # Do not launch if the full internal limit PLUS finalization buffer
            # cannot fit. Avoid killing a solver just before it saves incumbent.
            if deadline-time.monotonic()<wall+5:
                print('BUDGET STOP: remaining jobs untouched; no active worker',flush=True);break
            p=OUT/k;p.mkdir(parents=True,exist_ok=True)
            ids=[int(x.name[7:]) for x in p.glob('attempt*') if x.name[7:].isdigit()]
            folder=p/f'attempt{max(ids,default=0)+1:03}'
            print(f'[{i}/{len(jobs)}] {k} elapsed={time.monotonic()-start:.1f}s | all {ledger()}/{len(ALL)} accepted',flush=True)
            try:
                status=d.supervise([sys.executable,'-u',str(Path(__file__).resolve()),'--worker',k,
                  '--folder',str(folder),'--limit',str(limit)],folder,wall)
            except KeyboardInterrupt:
                d.atomic(p/'result.json',{'classification':'INTERRUPTED_UNRESOLVED','attempt_path':folder.relative_to(OUT).as_posix()});raise
            rp=folder/'result.json'
            if status=='EXIT_OK' and rp.exists():
                out=d.load(rp)
                assert out['parent_registration']==k and out['solver_model_sha256']==d.sha(ROOT/'src/model.py')
                if out.get('solution_sha256'):assert d.sha(folder/'solution.npz')==out['solution_sha256']
            else:out={'classification':status if status!='EXIT_OK' else 'MISSING_RESULT_UNRESOLVED'}
            out['attempt_path']=folder.relative_to(OUT).as_posix();d.atomic(p/'result.json',out)
            print('CASE_END',k,out['classification'],flush=True);ledger()
            if out['classification'] in ('WORKER_ERROR','MISSING_RESULT_UNRESOLVED','UNEXPECTED_INFEASIBLE_HOLD'):break
    finally:print('Accepted',ledger(),'/',len(ALL),'no automatic retry',flush=True)

def preflight():
    verify()
    for k in ALL:
        j=d.REG[k];b=d.create_model(j,m.cap(j['case']) if j.get('derived_C2') else None)
        if 'eps' in j:b=b.with_rows([(b.economic,-np.inf,r.cap_bounds(j['case'],j['form'],j['eps'])['C_U'])])
        assert len(b.d['load'])==8760 and b.n>0
    print('15 annual model constructions PASS; no solves; C3 actual capacities are obtained from verified C2 only.',flush=True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--wave',choices=['FAST','RO','ALL'],default='ALL')
    p.add_argument('--budget-minutes',type=float,default=60)
    p.add_argument('--retry-unresolved',action='store_true')
    p.add_argument('--verify-only',action='store_true')
    p.add_argument('--worker',choices=ALL)
    p.add_argument('--folder',type=Path);p.add_argument('--limit',type=int)
    a=p.parse_args()
    if a.worker:worker(a.worker,a.folder,a.limit)
    elif a.verify_only:preflight()
    else:
        verify()
        for w in (['FAST','RO'] if a.wave=='ALL' else [a.wave]):run_wave(w,a.budget_minutes,a.retry_unresolved)
if __name__=='__main__':main()
