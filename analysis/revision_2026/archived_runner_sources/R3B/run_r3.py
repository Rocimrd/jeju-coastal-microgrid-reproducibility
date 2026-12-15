"""R3 staged CPLEX runner. Default first gate = six L/H replays; no false completion.
Full CPLEX run on a licensed local installation. Results per case, resume, logs, manifest.
"""
from model import *
import argparse, datetime, os, sys, threading, traceback
from pathlib import Path
PCASES=[L,'W100-H03000','W100-H05000',H,'W050-H10000']
MCASES=[H,'W100-H03000','W100-H05000','W100-H08000','W100-H10000']
ES=[.00001,.00005,.0001,.0005,.001]

def key(v):return str(v).replace('.','p')
def epkey(e):return f'eps{round(e*1e7):05}' # fraction -> exact integer tag

def cap_bounds(case,form,e):
    a=BASE[case,form];U=float(a['U']);L0=float(a['L']);assert U>0 and abs(U-L0)<max(.1,.1*e*U)
    # archive roundoff guard, retain raw values; economic objective cap matches original definition
    lo=min(U,L0)-.001
    return dict(U=U,L_raw=L0,L_conservative=lo,epsilon=e,C_U=(1+e)*U,C_L=(1+e)*lo,absolute_slack=e*U)

def get_archived_extreme(case,form,kind):
    w,h=case_nums(case);a=AUD[(AUD.water_scale_percent==w)&(AUD.H2_service_kg_day==h)&(AUD.formulation==form)&(AUD.audit_mode==kind.upper())].iloc[0]
    assert a.cplex_status=='Optimal' and a.successful==1
    return dict(incumbent=float(a.audit_objective_value),best_bound=float(a.best_bound),economic=float(a.economic_objective_USD),archive=True)

def manifest():
    jobs=[]
    def add(group,case,variant,form,objective,**kw):jobs.append(dict(group=group,case=case,variant=variant,form=form,objective=objective,**kw))
    for case in [L,H]:
        for f in ['C1','C2','C3']:add('REPLAY',case,'base',f,'economic',fixed_archive=f=='C3')
    # E baseline epsilon bounds already archived; new alternatives plus overlap witness.
    for case in ALL:
        for e in ES:
            if e!=.0001:
                for form in ('C1','C2'):
                    for kind in ('minro','maxro'):add('E_PILOT' if case in [L,T,H] else 'E_REST',case,epkey(e),form,kind,eps=e)
            if e==.0001 or case in [L,T,H]:add('E_COMMON',case,epkey(e),'PAIR','common',eps=e,conditional=True)
    for case in ALL:
        add('HARD',case,'hard','C3','feasible',fixed_archive=True,hard=True)
        add('HARD',case,'hard','C1','feasible',hard=True,conditional=True)
    for case in PCASES:
        for ch in [100,250,500,1000,1250,2500]:add('P',case,'A_H'+key(ch),'C3','economic',fixed_archive=True,cw=100,ch=ch)
        for ch in [13,130,1300,13000,250000]:add('P',case,'B_H'+key(ch),'C3','economic',fixed_archive=True,cw=10000,ch=ch)
        for pri in ['water','hydrogen']:add('P_LEX',case,'lex_'+pri,'C3','lex',fixed_archive=True,priority=pri)
    for case in MCASES:
        for v in ['tank-only','ro-only','equal','independent']:add('M',case,v,'C3','syscost',fixed_archive=True,hard=True,augment=v)
        add('M',case,'ro-only-min','C3','minro',fixed_archive=True,hard=True,augment='ro-only')
        add('M',case,'equal-min','C3','multiplier',fixed_archive=True,hard=True,augment='equal')
    # Fig S1 original factors rounded, not identity; new re-render comparison only
    for v,cw,ch,sc in [('event1x',100,2500,None),('event100x',10000,250000,None),('event_RO64p1',10000,250000,(1.641,1.)),('event_equal52p8',10000,250000,(1.528,1.528))]:add('FIG',H,v,'C3','economic',fixed_archive=True,cw=cw,ch=ch,water_scale=list(sc) if sc else None)
    for group,variants in [('S_RO',[('O1',dict(ro_case='O1')),('O2',dict(ro_case='O2')),('O3',dict(ro_case='O3')),('O4',dict(ro_case='O4'))]),('S_TANK',[(key(c),dict(tank_price=c)) for c in [40,160,320,800]]),('S_PCC',[(key(c),dict(pcc=c)) for c in [1.,2.]])]:
        for case in [L,H]:
            for v,kw in variants:
                for form,hard,obj in [('C1',False,'economic'),('C2',False,'economic'),('C3',False,'economic'),('C3',True,'feasible')]:add(group,case,v,form,obj,hard=hard,derived_C2=form=='C3',**kw)
    for case in [L,H]:
        for v in [55,60]:
            for hard in [False,True]:add('S_OPTIONAL',case,'EL'+key(v),'C3','feasible' if hard else 'economic',hard=hard,fixed_archive=True,el=v)
    for v,kw in [('DG_curve',dict(dg_curve=True)),('BESS85',dict(bess_eta=math.sqrt(.85)))]:
        for hard in [False,True]:add('S_OPTIONAL',H,v,'C3','feasible' if hard else 'economic',hard=hard,fixed_archive=True,**kw)
    return jobs

def jid(j):return '__'.join([j['group'],j['case'],j['variant'],j['form'],j['objective']])

def qa_result(o,m,x,kind):
    st=o['solver_status'];r=o.get('residual');pass_=bool(r and r['pass_']);cplex=o['backend']=='cplex';strict=cplex and o['version'].startswith('22.1.2')
    if st=='PROVEN_INFEASIBLE':return 'PROVEN_INFEASIBLE' if strict else 'INDEPENDENT_SOLVER_INFEASIBLE'
    if not pass_ or x is None:return 'UNRESOLVED'
    if o.get('objective_rebuild_error') is None or o['objective_rebuild_error']>max(.01,1e-9*abs(o['incumbent'])):return 'UNRESOLVED'
    if m.idx:
        s=summarize(m,x);phy=s['independent_physical_residual']
        if max(phy.values())>1e-5 or phy.get('fixed_capacity_violation',0)>1e-6:return 'UNRESOLVED'
        if m.meta.get('hard') and (max(s['water_shortage'],s['hydrogen_shortage'])>.001 or max(np.max(x[m.idx['Wsh']]),np.max(x[m.idx['Hsh']]))>1e-6):return 'UNRESOLVED'
    if not strict:return 'INDEPENDENT_WITNESS' if kind=='feasible' else 'INDEPENDENT_RESULT'
    if kind=='feasible':return 'PROVEN_FEASIBLE'
    if st=='OPTIMAL' and o['best_bound'] is not None and o['incumbent'] is not None:
        g=abs(o['incumbent']-o['best_bound']);tol=max(1e-6,abs(o['incumbent'])*1e-6)
        if kind in ('water','hydrogen'):tol=.001
        if g<=tol+1e-7:return 'NEW_CERTIFIED'
    return 'NEW_INCUMBENT_ONLY'

class Runner:
    def __init__(self,args):
        self.a=args;self.out=args.output;self.out.mkdir(parents=True,exist_ok=True);self.started=time.monotonic();self.done=0;self.count=0
        self.jhash=digest(__file__);self.mhash=digest(ROOT/'src/model.py');self.ihash=digest(ROOT/'input/model_input_full.csv');self.phash=digest(ROOT/'input/parameters.json')
        self.archive_hash=digest(ROOT/'archive/tight_base.json');self.context=dict(runner_sha256=self.jhash,model_sha256=self.mhash,input_sha256=self.ihash,parameter_sha256=self.phash,archive_sha256=self.archive_hash,backend=args.backend,time_limit=args.time_limit,solver_profile='R3A-v1');
        receipt=self.out/'EXECUTION_RECEIPT.json'
        if receipt.exists():
            if json.loads(receipt.read_text())!=self.context:raise SystemExit('Run context changed. Use a NEW output directory (no silent reuse).')
        else:receipt.write_text(json.dumps(self.context,indent=2))
        if not (self.out/'REGISTERED_JOBS.json').exists():(self.out/'REGISTERED_JOBS.json').write_text(json.dumps(manifest(),indent=2))
    def read(self,j):
        p=self.out/jid(j)/'result.json';return json.loads(p.read_text()) if p.exists() else None
    def store(self,j,m,x,o,kind,extra=None,attempt=1):
        root=self.out/jid(j);d=root/f'attempt{attempt}';out=save(d,m,x,o,kind,dict(job=j,**(extra or {})))
        (root/'result.json.tmp').write_text(json.dumps(out,indent=2,allow_nan=False));(root/'result.json.tmp').replace(root/'result.json');return out
    def cached(self,j):
        x=self.read(j)
        return x if x and x.get('job')==j and x.get('classification') in ('NEW_CERTIFIED','PROVEN_FEASIBLE','PROVEN_INFEASIBLE','INDEPENDENT_RESULT','INDEPENDENT_WITNESS','INDEPENDENT_SOLVER_INFEASIBLE','COMMON_WITNESS','COMMON_UNDER_ARCHIVE_CAP','SEPARATED_BY_BOUND','ARCHIVE_FEASIBLE_WITNESS','NO_COMMON_UNDER_ARCHIVE_CAP') else None
    def call(self,j,m,c,kind,tag='',extra=None):
        cached=self.cached(j)
        if cached:return cached
        root=self.out/jid(j);root.mkdir(parents=True,exist_ok=True);max_tries=2 if self.a.retry else 1
        existing=[int(p.name[7:]) for p in root.glob('attempt*') if p.is_dir() and p.name[7:].isdigit()];start_attempt=max(existing,default=0)
        for retry_idx in range(1,max_tries+1):
            attempt=start_attempt+retry_idx
            attempt_dir=root/f'attempt{attempt}';attempt_dir.mkdir(exist_ok=True);log=attempt_dir/'solver.log'
            # No solver calls on heartbeat thread. Read only the most recent log line.
            ev=threading.Event();start=time.monotonic()
            def heartbeat():
                while not ev.wait(30):
                    tail=''
                    if log.exists():
                        with log.open('rb') as f:f.seek(max(0,log.stat().st_size-4096));tail=f.read().decode(errors='replace').strip().splitlines()[-1:]
                    print(f'  heartbeat {jid(j)} elapsed={time.monotonic()-start:.0f}s {tail}',flush=True)
            th=threading.Thread(target=heartbeat,daemon=True);th.start()
            try:
                x,o=solve(m,c,self.a.backend,self.a.time_limit*(4 if retry_idx==2 else 1),gap=0 if kind in ('water','hydrogen') else 1e-6,absgap=.001 if kind in ('water','hydrogen') else 1e-6,log=log)
            finally:ev.set();th.join()
            cl=qa_result(o,m,x,kind);o['classification']=cl
            if x is not None and 'caps' in (extra or {}) and m.idx and 'economic' not in kind:
                bs=extra['caps'];econ=float(m.economic@x);o['economic_cap_excess_USD']=max(0.,econ-bs['C_U'])
                if econ>bs['C_U']+.01:o['classification']=cl='UNRESOLVED'
            if x is not None and kind in ('minro','maxro') and m.idx:
                o['RO_incumbent_m3_h']=float(x[m.idx['K_RO']][0]);o['RO_bound_m3_h']=None if o['best_bound'] is None else float(o['best_bound'])*(1 if kind=='minro' else -1)
            out=self.store(j,m,x,o,kind,dict(extra or {},attempt=attempt),attempt);print(f"  {cl} status={o['solver_status']} U={o['incumbent']} LB={o['best_bound']} gap={o['relative_gap']} sec={o['runtime_s']:.1f}",flush=True)
            if cl not in ('UNRESOLVED','NEW_INCUMBENT_ONLY'):break
        return out
    def model(self,j):
        kw={k:j[k] for k in ['hard','cw','ch','tank_price','pcc','ro_case','el','bess_eta','dg_curve','augment'] if k in j};fixed=None
        if j.get('fixed_archive'):fixed=cap(j['case'])
        if j.get('derived_C2'):
            jj={k:v for k,v in j.items() if k not in ('derived_C2','hard')};jj.update(form='C2',objective='economic',hard=False,derived_C2=False)
            # find exact canonical registry C2, not dictionary guess
            jj=next(a for a in manifest() if a['group']==j['group'] and a['case']==j['case'] and a['variant']==j['variant'] and a['form']=='C2')
            o=self.read(jj)
            if not o or o.get('classification') not in ('NEW_CERTIFIED','INDEPENDENT_RESULT'):raise RuntimeError('C2 not certified: '+jid(jj))
            fixed=np.array([o['summary'][k] for k in KS])
        if j.get('water_scale'):
            fixed=fixed.copy();fixed[4:6]*=j['water_scale']
        return build(j['case'],j['form'],fixed=fixed,**kw)
    def common_job(self,j):
        case=j['case'];e=j['eps'];bs=[cap_bounds(case,f,e) for f in ('C1','C2')];rr=[]
        for f in ('C1','C2'):
            r=[]
            for kind in ('minro','maxro'):
                if e==.0001:
                    z=get_archived_extreme(case,f,kind);r.append(z['best_bound'])
                else:
                    jj=next(a for a in manifest() if a['case']==case and a['form']==f and a['objective']==kind and a.get('eps')==e)
                    z=self.read(jj)
                    if not z or z.get('RO_bound_m3_h') is None:raise RuntimeError('Missing extrema evidence: '+jid(jj))
                    r.append(z.get('RO_bound_m3_h'))
            rr.append(r)
        # An outer-range separation is sufficient (either ordering); overlapping ranges are not sufficient.
        separated=all(v is not None for v in rr[0]+rr[1]) and max(rr[0][0]-rr[1][1],rr[1][0]-rr[0][1])>=.001
        if separated:
            p=self.out/jid(j);p.mkdir(exist_ok=True);o=dict(job=j,classification='SEPARATED_BY_BOUND' if self.a.backend=='cplex' or e==.0001 else 'INDEPENDENT_SEPARATED_BY_BOUND',ranges=rr,caps=bs,backend='archive_and_or_cplex');(p/'result.json').write_text(json.dumps(o,indent=2));return o
        old=self.cached(j)
        if old and old.get('classification') in ('COMMON_WITNESS','COMMON_UNDER_ARCHIVE_CAP','NO_COMMON_UNDER_ARCHIVE_CAP','SEPARATED_BY_BOUND'):return old
        a=build(case,'C1');b=build(case,'C2');m=common(a,b,bs[0]['C_U'],bs[1]['C_U']);o=self.call(j,m,np.zeros(m.n),'feasible',extra=dict(caps=bs,ranges=rr))
        if o['classification'] in ('PROVEN_FEASIBLE','INDEPENDENT_WITNESS'):
            root=self.out/jid(j);sol=root/f"attempt{o['attempt']}"/'solution.npz';xx=np.load(sol)['x'];sa=summarize(a,xx[:a.n]);sb=summarize(b,xx[a.n:]);ra=residual(a,xx[:a.n]);rb=residual(b,xx[a.n:]);diff=abs(sa['K_RO']-sb['K_RO']);valid=ra['pass_'] and rb['pass_'] and diff<=1e-5 and sa['economic_objective']<=bs[0]['C_U']+1e-7 and sb['economic_objective']<=bs[1]['C_U']+1e-7
            if valid:
                o['classification']='COMMON_WITNESS' if all(s['economic_objective']<=v['C_L']-.01 for s,v in zip([sa,sb],bs)) else 'COMMON_UNDER_ARCHIVE_CAP'
                if self.a.backend!='cplex':o['classification']='INDEPENDENT_'+o['classification']
            else:o['classification']='UNRESOLVED'
            o.update(C1=sa,C2=sb,C1_QA=ra,C2_QA=rb,K_RO_difference=diff)
            if valid and o['classification']=='COMMON_UNDER_ARCHIVE_CAP':
                ji=dict(j,variant=j['variant']+'_inner_cap');mi=common(a,b,bs[0]['C_L']-.01,bs[1]['C_L']-.01);ii=self.call(ji,mi,np.zeros(mi.n),'feasible',extra=dict(caps=bs,ranges=rr));o['inner_cap_trial']=dict(classification=ii.get('classification'),solver_status=ii.get('solver_status'))
                if ii.get('classification')=='PROVEN_FEASIBLE':
                    ip=self.out/jid(ji)/f"attempt{ii['attempt']}"/'solution.npz';xi=np.load(ip)['x'];ia,ib=summarize(a,xi[:a.n]),summarize(b,xi[a.n:]);ir1,ir2=residual(a,xi[:a.n]),residual(b,xi[a.n:]);
                    if ir1['pass_'] and ir2['pass_'] and abs(ia['K_RO']-ib['K_RO'])<=1e-5 and ia['economic_objective']<=bs[0]['C_L']-.001 and ib['economic_objective']<=bs[1]['C_L']-.001:
                        o['classification']='COMMON_WITNESS';o['inner_C1']=ia;o['inner_C2']=ib
            for f,mm,ss in [('C1',a,xx[:a.n]),('C2',b,xx[a.n:])]:
                df=pd.DataFrame({'datetime':X0.datetime,**{k:ss[i] for k,i in mm.idx.items() if len(i)==8760}});df.to_csv(root/(f+'_dispatch.csv.gz'),index=False,compression='gzip',float_format='%.17g')
        elif o['classification']=='PROVEN_INFEASIBLE':o['classification']='NO_COMMON_UNDER_ARCHIVE_CAP'
        (self.out/jid(j)/'result.json').write_text(json.dumps(o,indent=2,allow_nan=False));return o
    def lex(self,j):
        m=self.model(j);first=j['priority'];second='hydrogen' if first=='water' else 'water';constraints=[];res=[]
        for i,k in enumerate([first,second,'syscost'],1):
            mm=m.with_rows(constraints);jj=dict(j,variant=j['variant']+f'_stage{i}',objective=k);z=self.call(jj,mm,mm.obj(k),k,extra=dict(priority_constraints=[(None,r[2]) for r in constraints]));res.append(z)
            if z['classification'] not in ('NEW_CERTIFIED','INDEPENDENT_RESULT'):break
            if k in ('water','hydrogen'):
                u=z['incumbent'];l=z['best_bound'];
                if u is None or l is None or u-l>.0010001:break
                constraints.append((m.obj(k),-np.inf,u+.001))
        # JSON permits no infinite constraint record; represent lower None above at source.
        root=self.out/jid(j);root.mkdir(exist_ok=True);o=dict(job=j,classification=res[-1]['classification'] if len(res)==3 and res[-1]['classification'] in ('NEW_CERTIFIED','INDEPENDENT_RESULT') else 'UNRESOLVED',stages=[dict(stage=i+1,classification=z['classification'],incumbent=z.get('incumbent'),best_bound=z.get('best_bound')) for i,z in enumerate(res)],summary=res[-1].get('summary'));(root/'result.json').write_text(json.dumps(o,indent=2,allow_nan=False));return o
    def one(self,j):
        if j['objective']=='common':return self.common_job(j)
        old=self.cached(j)
        if old:return old
        if j['objective']=='lex':return self.lex(j)
        m=self.model(j);kind=j['objective'];extra={}
        if 'eps' in j:
            bs=cap_bounds(j['case'],j['form'],j['eps']);m=m.with_rows([(m.economic,-np.inf,bs['C_U'])]);extra['caps']=bs
        if j['group']=='HARD' and j['form']=='C1' and j['case'] in (L,H):
            case=j['case'];prefix='base' if case==L else 'high_coupling';x=witness_from_dispatch(m,pd.read_csv(ROOT/'archive'/f'{prefix}_full_coupled.csv'),cap(case,'C1'));r=residual(m,x);s=summarize(m,x);assert r['pass_'] and max(s['water_shortage'],s['hydrogen_shortage'])<=.001
            return self.store(j,m,x,dict(backend='archive',classification='ARCHIVE_FEASIBLE_WITNESS',solver_status='NOT_RUN',residual=r,runtime_s=0),kind)
        return self.call(j,m,m.obj(kind),kind,extra=extra)
    def replay_gate(self):
        jobs=[j for j in manifest() if j['group']=='REPLAY'];records=[]
        for j in jobs:
            z=self.read(j)
            if not z or z.get('classification') not in ('NEW_CERTIFIED','INDEPENDENT_RESULT') or z.get('best_bound') is None:return False,records
            case=j['case'];f=j['form'];w,h=case_nums(case);row=CORE[(CORE.water_scale_percent==w)&(CORE.H2_demand_kg_day==h)].iloc[0]
            if f=='C3':target=float(row.objective_reevaluated_USD);unc=abs(target)*1e-4 # reported core tolerance, not a proven bound
            else:a=BASE[case,f];target=a['U'];unc=abs(a['U']-a['L'])
            obj=z['incumbent'];bound=z['best_bound'];err=abs(obj-target);allowed=max(.1,unc+abs(obj-bound));passed=err<=allowed;records.append(dict(job=jid(j),objective=obj,archive_objective=target,absolute_difference=err,allowance=allowed,old_uncertainty_type='nominal_core_tolerance_not_bound' if f=='C3' else 'archive_U_L',pass_=passed))
        (self.out/'REPLAY_GATE.json').write_text(json.dumps(records,indent=2));return all(z['pass_'] for z in records),records
    def run(self,jobs):
        self.count=len(jobs);ledger=[]
        for i,j in enumerate(jobs,1):
            print(f'[{i}/{len(jobs)}] {jid(j)} elapsed={time.monotonic()-self.started:.1f}s',flush=True)
            try:z=self.one(j);entry=dict(job_id=jid(j),group=j['group'],case=j['case'],classification=z.get('classification'),status=z.get('solver_status'),incumbent=z.get('incumbent'),best_bound=z.get('best_bound'),elapsed_s=z.get('runtime_s'))
            except Exception as e:
                entry=dict(job_id=jid(j),group=j['group'],case=j['case'],classification='BLOCKED_OR_ERROR',error=str(e));p=self.out/jid(j);p.mkdir(exist_ok=True);(p/'error.txt').write_text(traceback.format_exc());print(entry,flush=True)
                # A license/runtime or model construction failure is not a valid numerical result. Stop further run.
                ledger.append(entry);pd.DataFrame(ledger).to_csv(self.out/'last_invocation.csv',index=False);raise
            ledger.append(entry);pd.DataFrame(ledger).to_csv(self.out/'last_invocation.csv',index=False)
        print(pd.Series([z['classification'] for z in ledger]).value_counts(),flush=True)

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--list',action='store_true');ap.add_argument('--group',choices=['REPLAY','E_PILOT','E_REST','E_COMMON','HARD','P','P_LEX','M','FIG','S_RO','S_TANK','S_PCC','S_OPTIONAL','PILOT','ALL'],default='REPLAY');ap.add_argument('--case',nargs='*');ap.add_argument('--backend',choices=['cplex','highs'],default='cplex');ap.add_argument('--time-limit',type=float,default=3600);ap.add_argument('--no-retry',dest='retry',action='store_false');ap.add_argument('--output',type=Path,default=ROOT/'results');a=ap.parse_args();jobs=manifest();ids=[jid(j) for j in jobs];assert len(ids)==len(set(ids)), 'Duplicate job IDs'
    if a.list:
        df=pd.DataFrame([dict(job_id=jid(j),**j) for j in jobs]);df.to_csv(ROOT/'evidence'/'registered_jobs.csv',index=False);print(df.groupby('group').size().to_string());return
    if a.backend=='cplex':
        import cplex
        c=cplex.Cplex();v=c.get_version();c.end();print('CPLEX version:',v,flush=True)
        if not v.startswith('22.1.2'):raise SystemExit('Expected CPLEX 22.1.2, found '+v)
    run=Runner(a)
    if a.group!='REPLAY':
        ok,r=run.replay_gate()
        if not ok:raise SystemExit('REPLAY gate not passed. Run REPLAY first; review REPLAY_GATE.json.')
    if a.group=='PILOT':selected=[j for j in jobs if j['group']=='E_PILOT' or (j['group']=='E_COMMON' and j['case'] in [L,T,H]) or (j['group']=='P' and j['case'] in [L,H]) or j['group']=='HARD']
    elif a.group=='ALL':selected=[j for j in jobs if j['group']!='REPLAY']
    else:selected=[j for j in jobs if j['group']==a.group]
    if a.case:selected=[j for j in selected if j['case'] in a.case]
    run.run(selected)
    if a.group=='REPLAY':
        ok,r=run.replay_gate();print('REPLAY_GATE', 'PASS' if ok else 'HOLD',flush=True)
        if not ok:raise SystemExit(2)
if __name__=='__main__':main()
