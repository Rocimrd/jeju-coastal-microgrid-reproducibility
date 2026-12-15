"""R3B pilot orchestration. Retains unmodified R3A model/runner and solver context.
Verified R3A returns must be present. An unresolved E endpoint blocks only its own
common-RO test. No failed or missing case is treated as a success.
"""
import argparse,csv,json,os,sys,time,traceback,hashlib,shutil
from pathlib import Path
import run_r3 as r
from types import SimpleNamespace
ROOT=r.ROOT
OUT=ROOT/'results'
EVID=ROOT/'evidence'
JOBS=r.manifest()
PILOT=[j for j in JOBS if j['group']=='E_PILOT' or (j['group']=='E_COMMON' and j['case'] in [r.L,r.T,r.H]) or (j['group']=='P' and j['case'] in [r.L,r.H]) or j['group']=='HARD']
EXPECTED={'E_PILOT':48,'P':22,'HARD':50,'E_COMMON':15}
GOOD={'E_PILOT':{'NEW_CERTIFIED'},'P':{'NEW_CERTIFIED'},'HARD':{'PROVEN_FEASIBLE','PROVEN_INFEASIBLE','ARCHIVE_FEASIBLE_WITNESS'},'E_COMMON':{'COMMON_WITNESS','NO_COMMON_UNDER_ARCHIVE_CAP','SEPARATED_BY_BOUND'}}
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def atomic(p,obj):
    q=p.with_suffix(p.suffix+'.tmp');q.write_text(json.dumps(obj,indent=2,allow_nan=False),encoding='utf-8');q.replace(p)
def verify():
    rows=list(csv.DictReader((ROOT/'R3B_SHA256.csv').open(encoding='utf-8-sig')))
    for row in rows:
        p=ROOT/row['path']
        if not p.is_file() or p.stat().st_size!=int(row['bytes']) or sha(p)!=row['sha256']:raise RuntimeError('R3B immutable receipt mismatch: '+row['path'])
    for group,n in EXPECTED.items():assert sum(j['group']==group for j in PILOT)==n
    assert len(PILOT)==135 and len({r.jid(j) for j in PILOT})==135
    # Independent prior audit binds all original replay result files; no unchecked solver substitutions.
    audit=json.loads((EVID/'R3B_REPLAY_GATE_AUDIT.json').read_text());assert audit['status']=='PASS' and len(audit['records'])==6
    args=SimpleNamespace(output=OUT,backend='cplex',time_limit=3600,retry=True)
    runner=r.Runner(args)
    ok,rec=runner.replay_gate();assert ok and len(rec)==6,'REPLAY gate not passed'
    for j in JOBS:
        if j['group']=='REPLAY':
            z=runner.read(j);assert z['classification']=='NEW_CERTIFIED' and z['version'].startswith('22.1.2')
    print('R3B immutable files:',len(rows),'PASS; retained 6/6 replay PASS; 135 pilot registrations.',flush=True)
    return runner

def state(runner):
    rows=[]
    for j in PILOT:
        z=runner.read(j) or {};cl=z.get('classification','NOT_RUN')
        # A proof of no common RO under the archived cap is valid for that cap, not a universal service proof.
        rows.append(dict(job_id=r.jid(j),group=j['group'],case=j['case'],form=j['form'],variant=j['variant'],classification=cl,accepted=cl in GOOD[j['group']],solver_status=z.get('solver_status',''),incumbent=z.get('incumbent'),best_bound=z.get('best_bound'),relative_gap=z.get('relative_gap'),runtime_s=z.get('runtime_s')))
    df=r.pd.DataFrame(rows);df.to_csv(OUT/'R3B_PILOT_LEDGER.csv',index=False)
    summary={g:{'registered':n,'accepted':int(df.loc[df.group==g,'accepted'].sum()),'status_counts':{str(k):int(v) for k,v in df.loc[df.group==g,'classification'].value_counts().items()}} for g,n in EXPECTED.items()}
    total=int(df.accepted.sum());atomic(OUT/'R3B_PILOT_STATUS.json',dict(status='PILOT_CANDIDATE_COMPLETE_RETURN_FOR_REVIEW' if total==len(df) else 'HOLD',registered=len(df),accepted=total,groups=summary))
    print('R3B progress',total,'/',len(df),'accepted; other statuses remain HOLD.',flush=True)
    return df

def dependencies_ready(j,runner):
    if j.get('eps')==.0001:return True
    needed=[a for a in PILOT if a['group']=='E_PILOT' and a['case']==j['case'] and a.get('eps')==j.get('eps')]
    if len(needed)!=4:return False
    return all((runner.read(a) or {}).get('classification')=='NEW_CERTIFIED' and (runner.read(a) or {}).get('RO_bound_m3_h') is not None for a in needed)

def main():
    p=argparse.ArgumentParser();p.add_argument('--verify-only',action='store_true');p.add_argument('--group',choices=['ALL','E_PILOT','P','HARD','E_COMMON'],default='ALL');p.add_argument('--no-retry',action='store_true');a=p.parse_args();runner=verify();runner.a.retry=not a.no_retry
    if a.verify_only:return
    import cplex
    c=cplex.Cplex();ver=c.get_version();c.end();assert ver.startswith('22.1.2')
    print('CPLEX',ver,'; same 3600 s default, retry=',runner.a.retry,flush=True)
    t=time.monotonic();df=state(runner)
    errors=[]
    for g in EXPECTED:
        if a.group not in ('ALL',g):continue
        group=[j for j in PILOT if j['group']==g]
        print(f'\n=== R3B {g}: {len(group)} registered; elapsed {time.monotonic()-t:.1f}s ===',flush=True)
        chosen=[]
        for j in group:
            if g=='E_COMMON' and not dependencies_ready(j,runner):
                print('DEPENDENCY HOLD',r.jid(j),flush=True);continue
            z=runner.read(j) or {}
            if z.get('classification') in GOOD[g]:continue
            if z.get('classification')=='COMMON_UNDER_ARCHIVE_CAP':
                print('CONDITIONAL HOLD: archived-cap witness only',r.jid(j),flush=True);continue
            chosen.append(j)
        if chosen:
            try:runner.run(chosen)
            except Exception:
                errors.append(dict(group=g,error=traceback.format_exc()));atomic(OUT/'R3B_PILOT_ERRORS.json',errors);state(runner);raise
            if (OUT/'last_invocation.csv').exists():shutil.copy2(OUT/'last_invocation.csv',OUT/f'R3B_LAST_{g}.csv')
        else:print('No eligible unfinished jobs for this group.',flush=True)
        df=state(runner)
    print('Return the results for independent audit; do not start E_REST, M, FIG, S yet.',flush=True)
if __name__=='__main__':main()
