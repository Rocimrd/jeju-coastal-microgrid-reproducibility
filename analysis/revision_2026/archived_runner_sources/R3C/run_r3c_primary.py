"""R3C primary continuation. Preserve R3B and original solver/model; no hidden reruns.
Usage: python -u src/run_r3c_primary.py [--verify-only] [--group ...]
"""
import argparse, csv, hashlib, json, math, pathlib, time
from types import SimpleNamespace
import numpy as np
import pandas as pd
import run_r3 as r
import model as m

ROOT=r.ROOT
E=ROOT/'R3B_AUDIT'
OUT=ROOT/'results_r3c'
GROUPS=('P','P_LEX','M','FIG')
JOBS=[j for j in r.manifest() if (j['group']=='P' and j['case'] not in ('W100-H01000','W050-H08000')) or j['group'] in ('P_LEX','M','FIG')]
EXPECTED={'P':33,'P_LEX':10,'M':30,'FIG':4}
assert len(JOBS)==77 and {g:sum(j['group']==g for j in JOBS) for g in GROUPS}==EXPECTED
assert len({r.jid(j) for j in JOBS})==77
GOOD={'P':{'NEW_CERTIFIED'},'P_LEX':{'NEW_CERTIFIED'},'M':{'NEW_CERTIFIED','PROVEN_INFEASIBLE'},'FIG':{'NEW_CERTIFIED','REUSED_CERTIFIED_WITNESS'}}

def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def atomic(p,obj):
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_suffix(p.suffix+'.tmp');tmp.write_text(json.dumps(obj,indent=2,allow_nan=False),encoding='utf-8');tmp.replace(p)

def verify():
    for name,expected in [('PACKAGE_SHA256.csv',368),('R3B_SHA256.csv',412),('R3C_SHA256.csv',None)]:
        rows=list(csv.DictReader((ROOT/name).open(encoding='utf-8-sig')))
        if expected is not None and len(rows)!=expected: raise RuntimeError('Unexpected manifest count '+name)
        for row in rows:
            p=ROOT/row['path']
            if not p.is_file() or p.stat().st_size!=int(row['bytes']) or digest(p)!=row['sha256']:
                raise RuntimeError('Immutable mismatch: '+str(p))
        print(name, len(rows),'PASS',flush=True)
    gate=json.loads((E/'R3B_GATE_RECEIPT.json').read_text(encoding='utf-8'))
    if gate['status']!='PASS_NUMERICAL_PILOT' or gate['accepted']!=135:raise RuntimeError('R3B gate missing')
    for name,pp in [('source_sha256','src/model.py'),('input_sha256','input/model_input_full.csv'),('parameter_sha256','input/parameters.json')]:
        if digest(ROOT/pp)!=gate[name]:raise RuntimeError('Gate provenance mismatch '+pp)
    led=pd.read_csv(E/'R3B_INDEPENDENT_LEDGER.csv')
    assert len(led)==135 and led.job_id.nunique()==135
    original_ids={r.jid(j) for j in JOBS}
    if original_ids.intersection(led.job_id):raise RuntimeError('Repeated pilot jobs registered')
    # Verify each retained common witness against original matrices and the recorded inner caps.
    certs=json.loads((E/'COMMON_CERTIFICATES.json').read_text(encoding='utf-8'))
    for case in ('W100-H01000','W050-H05000','W050-H08000'):
        z=np.load(E/f'COMMON_WITNESS_{case}.npz')
        for form in ('C1','C2'):
            mm=m.build(case,form);x=z[form]
            assert m.residual(mm,x)['pass_'] and max(m.physical(mm,x).values())<=1e-5
            cost=math.fsum((mm.economic*x).tolist())
            for rec in certs:
                if rec['case']==case and rec['classification']=='COMMON_INNER_WITNESS':
                    cap=r.cap_bounds(case,form,rec['eps'])['C_L']
                    assert cap-cost>=.009999
        a=m.build(case,'C1');b=m.build(case,'C2')
        assert abs(float(z['C1'][a.idx['K_RO']][0])-float(z['C2'][b.idx['K_RO']][0]))<=1e-8
    print('R3B gate and retained common witnesses: PASS; R3C registrations:',EXPECTED,flush=True)

def build_runner():
    return r.Runner(SimpleNamespace(output=OUT,backend='cplex',time_limit=3600,retry=False))

def state(run):
    rows=[]
    for j in JOBS:
        a=run.read(j) or {};cl=a.get('classification','NOT_RUN')
        rows.append(dict(job_id=r.jid(j),group=j['group'],case=j['case'],form=j['form'],variant=j['variant'],classification=cl,accepted=cl in GOOD[j['group']],solver_status=a.get('solver_status'),incumbent=a.get('incumbent'),best_bound=a.get('best_bound'),relative_gap=a.get('relative_gap'),runtime_s=a.get('runtime_s')))
    df=pd.DataFrame(rows)
    OUT.mkdir(exist_ok=True)
    df.to_csv(OUT/'R3C_LEDGER.csv',index=False)
    stats={g:{'registered':EXPECTED[g],'accepted':int(df.loc[df.group==g,'accepted'].sum()),'status_counts':{str(k):int(v) for k,v in df.loc[df.group==g,'classification'].value_counts().items()}} for g in GROUPS}
    n=int(df.accepted.sum())
    atomic(OUT/'R3C_STATUS.json',dict(status='PRIMARY_CANDIDATE_COMPLETE_RETURN_FOR_REVIEW' if n==77 else 'HOLD',registered=77,accepted=n,groups=stats))
    return n

def reuse_fig(j,run):
    # Exact same model as the corresponding pilot P test; verified actual vector.
    v=j['variant'];p=E/f'FIG_REUSE_{v}.json';source=json.loads(p.read_text(encoding='utf-8'))
    x=np.load(E/f'FIG_REUSE_{v}.npz')['x']
    assert source['classification']=='NEW_CERTIFIED' and source['version'].startswith('22.1.2')
    original=source['job'];a=run.model(original);b=run.model(j)
    assert a.A.shape==b.A.shape and (a.A!=b.A).nnz==0
    for field in ('rl','ru','lb','ub','integer','economic'):
        assert np.array_equal(getattr(a,field),getattr(b,field))
    res=m.residual(b,x);assert res['pass_'] and max(m.physical(b,x).values())<=1e-5
    econ=math.fsum((b.economic*x).tolist())
    assert abs(econ-source['incumbent'])<=.01
    out={k:source[k] for k in ('backend','version','settings','solver_status','message','incumbent','solver_reported_objective','objective_rebuild_error','best_bound','relative_gap')}
    out.update(residual=res,classification='REUSED_CERTIFIED_WITNESS',runtime_s=0.0)
    return run.store(j,b,x,out,'economic',dict(reused_from=r.jid(original),original_runtime_s=source['runtime_s'],original_solution_sha256=digest(E/f'FIG_REUSE_{v}.npz'),attempt=1),1)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--verify-only',action='store_true')
    p.add_argument('--group',choices=('ALL',)+GROUPS,default='ALL')
    p.add_argument('--reuse-only',action='store_true',help='verify and materialize the two exact FIG pilot witnesses, without CPLEX')
    a=p.parse_args()
    verify()
    if a.verify_only:return
    run=build_runner()
    started=time.monotonic();done=state(run)
    # Reuse may be performed before other trials; no fresh solves for these two.
    for j in JOBS:
        if j['group']=='FIG' and j['variant'] in ('event1x','event100x'):
            if (run.read(j) or {}).get('classification') not in GOOD['FIG']:
                out=reuse_fig(j,run)
                print('REUSED',r.jid(j),out['classification'],flush=True)
    done=state(run)
    if a.reuse_only:return
    print('R3C primary: 77 registered; no automatic 4-hour retry; 3600 s per solver invocation; completed',done,flush=True)
    for g in GROUPS:
        if a.group not in ('ALL',g):continue
        sub=[j for j in JOBS if j['group']==g]
        for i,j in enumerate(sub,1):
            old=run.read(j) or {}
            if old.get('classification') in GOOD[g]:
                print(f'SKIP [{i}/{len(sub)}] {r.jid(j)} {old["classification"]}',flush=True);continue
            print(f'[{g} {i}/{len(sub)} | total {done}/77 accepted] {r.jid(j)} elapsed={time.monotonic()-started:.1f}s',flush=True)
            try:
                out=run.one(j)
                print('CASE_END',r.jid(j),out.get('classification'),out.get('solver_status'),flush=True)
            finally:
                done=state(run)
                print('R3C progress',done,'/77 accepted',flush=True)
    print('R3C primary invocation ended. Read R3C_STATUS.json. Return for independent audit; E_REST and S groups NOT_RUN.',flush=True)
if __name__=='__main__': main()
