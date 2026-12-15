"""R3D bounded pilot. Frozen model.py and run_r3.py are read-only.
No repeat of any R3A/B/C job. New CPLEX calls only on explicit wave.
A fixed-k witness proves common RO; a failed fixed-k point never proves disjoint sets.
"""
from __future__ import annotations
import argparse, csv, hashlib, json, math, os, subprocess, sys, time, traceback
from decimal import Decimal, localcontext
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import model as m
import run_r3 as r
ROOT=m.ROOT; OUT=ROOT/'results_r3d'; EVID=ROOT/'evidence'
REG={r.jid(j):j for j in r.manifest()}; PROTECTED=set(json.loads((EVID/'protected_ids.json').read_text()))
SCOPE={x['job_id']:x for x in csv.DictReader((EVID/'R3D_JOB_SCOPE.csv').open(encoding='utf-8-sig'))}
assert len(REG)==684 and len(PROTECTED)==218 and len(SCOPE)==466 and set(REG)==set(SCOPE)|PROTECTED and not set(SCOPE)&PROTECTED

def select(g,case,variant):
    return [k for k,j in REG.items() if j['group']==g and j['case']==case and j['variant']==variant]
E1=select('E_REST','W050-H03000','eps00500');E2=select('E_REST','W075-H10000','eps05000')
COMMON=select('E_COMMON','W050-H03000','eps01000')+select('E_COMMON','W100-H05000','eps01000')
RO=select('S_RO',m.H,'O1'); TANK=select('S_TANK',m.H,'320'); PCC=select('S_PCC',m.H,'2p0')
WAVES={'E1':E1,'E2':E2,'COMMON':COMMON,'RO':RO,'TANK':TANK,'PCC':PCC,'FIRST':E1+COMMON+RO}
assert [len(E1),len(E2),len(COMMON),len(RO),len(TANK),len(PCC)]==[4,4,2,4,4,4]
PILOT=E1+E2+COMMON+RO+TANK+PCC
GOOD={'NEW_CERTIFIED','PROVEN_FEASIBLE','PROVEN_INFEASIBLE','COMMON_INNER_WITNESS','SEPARATED_BY_OUTER_BOUND'}

def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def load(p):return json.loads(p.read_text(encoding='utf-8'))
def atomic(p,d):
    p.parent.mkdir(parents=True,exist_ok=True); t=p.with_suffix(p.suffix+'.tmp');t.write_text(json.dumps(d,indent=2,allow_nan=False),encoding='utf-8');t.replace(p)
def result(k):
    p=OUT/k/'result.json';return load(p) if p.is_file() else {}
def precise(c,x):return math.fsum(float(a)*float(b) for a,b in zip(c,x) if a and b)
def exact_excess(c,x,rhs):
    with localcontext() as ctx:
        ctx.prec=60;d=Decimal.from_float
        return float(sum((d(float(a))*d(float(b)) for a,b in zip(c,x) if a and b),Decimal(0))-d(float(rhs)))
def verify():
    rows=list(csv.DictReader((ROOT/'R3D_SHA256.csv').open(encoding='utf-8-sig')))
    assert len(rows)==len({x['path'] for x in rows})
    for x in rows:
        p=ROOT/x['path'];assert p.is_file() and p.stat().st_size==int(x['bytes']) and sha(p)==x['sha256'],p
    a=load(EVID/'R3C_audit_RECOMPUTED.json');assert a['vectors']==a['passed']==97 and not a['failures'] and a['no_solves']
    for k in PILOT:assert k in SCOPE and k not in PROTECTED
    print('R3D static files:',len(rows),'PASS; protected 218; registered remaining 466; pilot',len(PILOT),flush=True)
    return len(rows)

def create_model(j, fixed_override=None):
    kw={k:j[k] for k in ('hard','cw','ch','tank_price','pcc','ro_case','el','bess_eta','dg_curve','augment') if k in j}
    fixed=fixed_override
    if j.get('fixed_archive'):fixed=m.cap(j['case'])
    if j.get('derived_C2') and fixed is None:
        ck=next(k for k in select(j['group'],j['case'],j['variant']) if REG[k]['form']=='C2')
        q=result(ck)
        if q.get('classification')!='NEW_CERTIFIED':raise RuntimeError('DEPENDENCY HOLD: '+ck)
        fixed=np.array([q['summary'][k] for k in m.KS])
    return m.build(j['case'],j['form'],fixed=fixed,**kw)

def single(job, directory, kfix=None, group_id=None):
    directory.mkdir(parents=True,exist_ok=True)
    j=job;kind=j['objective'];base=create_model(j)
    if kfix is not None:
        base.lb=base.lb.copy();base.ub=base.ub.copy();i=base.idx['K_RO'];base.lb[i]=base.ub[i]=kfix
    mm=base;caps=None
    if j.get('eps') is not None:
        caps=r.cap_bounds(j['case'],j['form'],j['eps']);mm=base.with_rows([(base.economic,-np.inf,caps['C_U'])])
    x,o=m.solve(mm,mm.obj(kind),backend='cplex',limit=3600,gap=1e-6,absgap=1e-6,log=directory/'solver.log')
    original_res=o.get('residual');o['solver_sparse_residual']=original_res
    cl='UNRESOLVED';guard={}
    if o['version'].startswith('22.1.2'):
        if o['solver_status']=='PROVEN_INFEASIBLE' and x is None:cl='E_BASE_CONTRADICTION_HOLD' if caps else 'PROVEN_INFEASIBLE'
        elif x is not None:
            rr=m.residual(base,x);phy=m.physical(base,x);o['residual']=rr;o['physical_residual']=phy
            val=precise(mm.obj(kind),x);reported=o['solver_reported_objective'];o['precise_incumbent']=val
            objerr=abs(val-reported) if reported is not None else math.inf
            o['precise_objective_error']=objerr
            ok=rr['pass_'] and max(phy.values())<=1e-5 and phy.get('fixed_capacity_violation',0)<=1e-6 and objerr<=max(.01,1e-9*abs(val))
            if caps:
                exc=exact_excess(base.economic,x,caps['C_U']);guard['economic_cap_exact_excess_USD']=exc;ok=ok and exc<=1e-5
            if kfix is not None:guard['K_RO_fixed_error']=abs(float(x[base.idx['K_RO']][0])-kfix);ok=ok and guard['K_RO_fixed_error']<=1e-8
            if j.get('hard'):
                ok=ok and all(float(np.maximum(x[base.idx[col]],0).sum())<=.001 and float(np.max(x[base.idx[col]]))<=1e-6 for col in ('Wsh','Hsh'))
            if ok:
                if kind=='feasible':cl='PROVEN_FEASIBLE'
                elif o['solver_status']=='OPTIMAL' and o['best_bound'] is not None and abs(val-o['best_bound'])<=max(1e-6,abs(val)*1e-6)+1e-7:cl='NEW_CERTIFIED'
                else:cl='NEW_INCUMBENT_ONLY'
            if kind in ('minro','maxro'):
                o['RO_incumbent_m3_h']=float(x[base.idx['K_RO']][0]);o['RO_bound_m3_h']=None if o['best_bound'] is None else (1 if kind=='minro' else -1)*float(o['best_bound'])
    o['classification']=cl
    extra={'job':j,'parent_registration':group_id,'fixed_k':kfix,'caps':caps,'numerical_guard':guard,'solver_model_sha256':sha(ROOT/'src/model.py')}
    out=m.save(directory,mm,x,o,kind,extra)
    print('CASE_END',cl,'U',o['incumbent'],'LB',o['best_bound'],'gap',o['relative_gap'],'sec',o['runtime_s'],flush=True)
    return out

def common_bounds(j):
    case=j['case'];e=j['eps'];assert e==.0001
    ranges=[]
    for f in ('C1','C2'):
        ranges.append([r.get_archived_extreme(case,f,'minro')['best_bound'],r.get_archived_extreme(case,f,'maxro')['best_bound']])
    lo=max(q[0] for q in ranges);hi=min(q[1] for q in ranges)
    return ranges,lo,hi

def worker(k,d,f=None,kfix=None):
    j=REG[k];assert k in PILOT and k not in PROTECTED
    if f:
        assert j['group']=='E_COMMON' and f in ('C1','C2') and kfix is not None
        j={'group':'E_COMMON_FIXED_K','case':j['case'],'variant':j['variant'],'form':f,'objective':'economic'}
    single(j,d,kfix,group_id=k)

def last_log(d):
    for p in (d/'solver.log',d/'worker_stdout.log'):
        try:
            with p.open('rb') as f:f.seek(max(0,p.stat().st_size-4000)); lines=f.read().decode(errors='replace').splitlines()
            if lines:return lines[-1][:200]
        except FileNotFoundError:pass
    return 'building model / starting worker'

def supervise(cmd,d,wall,heartbeat=30):
    d.mkdir(parents=True,exist_ok=True);start=time.monotonic();next_h=start+heartbeat;reason=None
    with (d/'worker_stdout.log').open('w',encoding='utf-8') as f:
        proc=subprocess.Popen(cmd,stdout=f,stderr=subprocess.STDOUT,cwd=ROOT,env={**os.environ,'PYTHONUTF8':'1','OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1'})
        try:
            while proc.poll() is None:
                now=time.monotonic()
                if now-start>=wall:reason='WALL_LIMIT_UNRESOLVED';break
                if now>=next_h:print(f' heartbeat {d.name} elapsed={now-start:.0f}s | {last_log(d)}',flush=True);next_h=now+heartbeat
                time.sleep(.25)
        except KeyboardInterrupt:reason='INTERRUPTED_UNRESOLVED'
        if reason and proc.poll() is None:
            proc.terminate()
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        code=proc.wait()
    atomic(d/'supervisor.json',{'status':reason or ('EXIT_OK' if code==0 else 'WORKER_ERROR'), 'returncode':code,'elapsed_s':time.monotonic()-start,'wall_limit_s':wall})
    if reason=='INTERRUPTED_UNRESOLVED':raise KeyboardInterrupt
    return reason or ('EXIT_OK' if code==0 else 'WORKER_ERROR')

def attempt(k,deadline,f=None,kfix=None):
    p=OUT/k; p.mkdir(parents=True,exist_ok=True);ids=[int(x.name[7:]) for x in p.glob('attempt*') if x.name[7:].isdigit()];d=p/f'attempt{max(ids,default=0)+1:03}'
    wall=min(3900,deadline-time.monotonic())
    if wall<15:return {'classification':'BUDGET_NOT_RUN'}
    cmd=[sys.executable,'-u',str(Path(__file__).resolve()),'--worker',k,'--directory',str(d)]
    if f:cmd+=['--form',f,'--kfix',repr(kfix)]
    try:status=supervise(cmd,d,wall)
    except KeyboardInterrupt:
        atomic(p/'result.json',{'classification':'INTERRUPTED_UNRESOLVED','attempt_path':d.relative_to(OUT).as_posix()});raise
    rp=d/'result.json'
    if status=='EXIT_OK' and rp.exists():
        q=load(rp);assert q.get('parent_registration')==k and q['solver_model_sha256']==sha(ROOT/'src/model.py');q['attempt_path']=d.relative_to(OUT).as_posix();return q
    return {'classification':status if status!='EXIT_OK' else 'MISSING_RESULT_UNRESOLVED','attempt_path':d.relative_to(OUT).as_posix()}

def run_common(k,deadline):
    j=REG[k];ranges,lo,hi=common_bounds(j)
    if lo-hi>=.001:return {'classification':'SEPARATED_BY_OUTER_BOUND','ranges':ranges,'separation':lo-hi,'job':j}
    kfix=(lo+hi)/2; caps={f:r.cap_bounds(j['case'],f,j['eps']) for f in ('C1','C2')};records={}
    for f in ('C1','C2'):
        # reuse a valid earlier witness for this exact fixed-k point, if available
        candidates=[]
        for q in sorted((OUT/k).glob('attempt*/result.json')):
            rec=load(q);sup=q.parent/'supervisor.json'
            if rec.get('parent_registration')==k and rec.get('fixed_k')==kfix and rec.get('job',{}).get('form')==f and sup.exists() and load(sup)['status']=='EXIT_OK' and rec.get('classification') in ('NEW_CERTIFIED','NEW_INCUMBENT_ONLY'):
                rec['attempt_path']=q.parent.relative_to(OUT).as_posix();candidates.append(rec)
        res=candidates[-1] if candidates else attempt(k,deadline,f,kfix)
        records[f]={a:res.get(a) for a in ('classification','precise_incumbent','best_bound','attempt_path','solver_status')}
    ok=all(records[f]['classification'] in ('NEW_CERTIFIED','NEW_INCUMBENT_ONLY') and records[f]['precise_incumbent'] is not None and records[f]['precise_incumbent']<=caps[f]['C_L']-.01 for f in ('C1','C2'))
    archive_ok=all(records[f]['classification'] in ('NEW_CERTIFIED','NEW_INCUMBENT_ONLY') and records[f]['precise_incumbent'] is not None and records[f]['precise_incumbent']<=caps[f]['C_U'] for f in ('C1','C2'))
    cl='COMMON_INNER_WITNESS' if ok else 'COMMON_ARCHIVE_ONLY_HOLD' if archive_ok else 'BUDGET_NOT_RUN' if any(q['classification']=='BUDGET_NOT_RUN' for q in records.values()) else 'FIXED_POINT_UNRESOLVED'
    return {'classification':cl,'job':j,'ranges':ranges,'fixed_k':kfix,'caps':caps,'records':records,'note':'Failure at this fixed k does not disprove common RO elsewhere.'}

def ledger():
    OUT.mkdir(exist_ok=True);rows=[]
    for k in PILOT:
        a=result(k);cl=a.get('classification','NOT_RUN');rows.append({'job_id':k,'group':REG[k]['group'],'case':REG[k]['case'],'classification':cl,'accepted':cl in GOOD,'solver_status':a.get('solver_status'),'incumbent':a.get('incumbent'),'best_bound':a.get('best_bound'),'relative_gap':a.get('relative_gap'),'runtime_s':a.get('runtime_s')})
    temp=OUT/'PILOT_LEDGER.tmp';
    with temp.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
    temp.replace(OUT/'PILOT_LEDGER.csv');n=sum(x['accepted'] for x in rows);atomic(OUT/'PILOT_STATUS.json',{'pilot_registered':len(rows),'accepted':n,'not_run':sum(x['classification']=='NOT_RUN' for x in rows),'other':len(rows)-n-sum(x['classification']=='NOT_RUN' for x in rows),'protected':218,'remaining_registry':466,'status':'PILOT_RETURN_FOR_REVIEW' if n==len(rows) else 'PARTIAL_HOLD'});return n

def run(wave,budget,retry):
    verify();import cplex
    c=cplex.Cplex();version=c.get_version();c.end();assert version.startswith('22.1.2'),version
    start=time.monotonic();deadline=start+budget*60;jobs=WAVES[wave];print('CPLEX',version,'wave',wave,'registered',len(jobs),'total budget',budget,'minutes; no automatic retry',flush=True)
    try:
        for i,k in enumerate(jobs,1):
            if time.monotonic()+15>=deadline:print('BUDGET STOP: remaining registrations untouched',flush=True);break
            q=result(k);cl=q.get('classification','NOT_RUN')
            if cl in GOOD or (q and not retry and cl not in ('DEPENDENCY_HOLD','BUDGET_NOT_RUN')):print('SKIP',k,cl,flush=True);continue
            j=REG[k]
            if j.get('derived_C2'):
                ck=next(x for x in select(j['group'],j['case'],j['variant']) if REG[x]['form']=='C2')
                if result(ck).get('classification')!='NEW_CERTIFIED':atomic(OUT/k/'result.json',{'classification':'DEPENDENCY_HOLD','job':j,'depends_on':ck});continue
            print(f'[{i}/{len(jobs)}] {k} elapsed={time.monotonic()-start:.1f}s | total pilot {ledger()}/{len(PILOT)}',flush=True)
            try:out=run_common(k,deadline) if j['group']=='E_COMMON' else attempt(k,deadline)
            except Exception as exc:out={'classification':'BLOCKED_OR_ERROR','error':str(exc),'traceback':traceback.format_exc()}
            atomic(OUT/k/'result.json',out);print('CASE_END',k,out.get('classification'),flush=True)
            if out.get('classification') in ('WORKER_ERROR','BLOCKED_OR_ERROR','MISSING_RESULT_UNRESOLVED','E_BASE_CONTRADICTION_HOLD'):print('STOP: execution failure, no later jobs started',flush=True);break
    finally:print('Pilot accepted',ledger(),'/',len(PILOT),'(remaining NOT_RUN/HOLD; no false completion)',flush=True)

def preflight():
    verify();checks=[]
    for k in PILOT:
        j=REG[k]
        if j['group']=='E_COMMON':
            ranges,lo,hi=common_bounds(j);assert lo<=hi
            for f in ('C1','C2'):
                b=m.build(j['case'],f);assert b.n>0;checks.append({'job':k,'form':f,'dimensions':list(b.A.shape),'fixed_k':(lo+hi)/2})
        else:
            b=create_model(j,m.cap(j['case']) if j.get('derived_C2') else None)
            if 'eps' in j:b=b.with_rows([(b.economic,-np.inf,r.cap_bounds(j['case'],j['form'],j['eps'])['C_U'])])
            assert b.n>0 and len(b.d['load'])==8760;checks.append({'job':k,'dimensions':list(b.A.shape),'derived_C2_static_placeholder':bool(j.get('derived_C2'))})
    print('Model construction:',len(checks),'PASS; no solves; derived C2 production capacity not guessed',flush=True)
    return checks

def main():
    p=argparse.ArgumentParser();p.add_argument('--wave',choices=WAVES,default='FIRST');p.add_argument('--budget-minutes',type=float,default=120);p.add_argument('--retry-unresolved',action='store_true');p.add_argument('--verify-only',action='store_true');p.add_argument('--worker',choices=PILOT);p.add_argument('--directory',type=Path);p.add_argument('--form');p.add_argument('--kfix',type=float);a=p.parse_args()
    if a.worker:worker(a.worker,a.directory,a.form,a.kfix)
    elif a.verify_only:preflight()
    else:assert a.budget_minutes>0;run(a.wave,a.budget_minutes,a.retry_unresolved)
if __name__=='__main__':main()
