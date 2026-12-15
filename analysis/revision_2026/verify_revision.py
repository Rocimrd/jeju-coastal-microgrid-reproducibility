"""Check archived evidence, reconstruct saved solutions, and compare reported aggregates.
No optimization solver is called. Run from any directory; write reports outside this repository.
"""
import os
os.environ["OPENBLAS_NUM_THREADS"]="1"
os.environ["OMP_NUM_THREADS"]="1"
os.environ["MKL_NUM_THREADS"]="1"
import argparse,csv,hashlib,json,math,sys
from pathlib import Path
from collections import Counter
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'frozen_model/src'))
import model as m
import numpy as np
import pandas as pd

def digest(f):return hashlib.sha256(f.read_bytes()).hexdigest()
def read(p):return json.loads(p.read_text(encoding='utf-8-sig'))
def rowcsv(p):return list(csv.DictReader(p.open(encoding='utf-8-sig',newline='')))
def check_provenance():
    rows=rowcsv(ROOT/'source_provenance.csv')
    assert len({r['proposed_path'] for r in rows})==len(rows)==1367
    for r in rows:
        f=ROOT/r['proposed_path']
        assert f.is_file() and f.stat().st_size==int(r['bytes']) and digest(f)==r['sha256'],r['proposed_path']
    return len(rows)

def reconstruct(d):
    meta=d['meta'];job=d.get('job',{})
    if meta.get('common'):
        a,b=[m.build(job['case'],form) for form in ('C1','C2')]
        caps=d['caps']
        inner='_inner_cap' in job['variant']
        limit=[c['C_L']-.01 if inner else c['C_U'] for c in caps]
        return m.common(a,b,*limit),[a,b]
    base=m.build(**meta)
    fixed=d.get('fixed_k')
    if fixed is None:fixed=d.get('K_RO_fixed')
    if fixed is None:fixed=d.get('fixed_RO')
    if isinstance(fixed,(float,int)):
        idx=base.idx['K_RO'];base.lb[idx]=base.ub[idx]=fixed
    added=[]
    cap=d.get('caps')
    if isinstance(cap,dict) and 'C_U' in cap:
        added.append((base.economic,-np.inf,cap['C_U']))
    pri=d.get('priority_constraints',[])
    if pri:
        first=job['priority'];second='hydrogen' if first=='water' else 'water'
        for k,r in zip([first,second],pri):added.append((base.obj(k),-np.inf,r[1]))
    return base.with_rows(added),[base]

def check_vector(f):
    d=read(f.with_name('result.json'))
    cl=d.get('classification','')
    with np.load(f,allow_pickle=False) as n:
        x=n['x']
    assert x.ndim==1 and np.isfinite(x).all()
    for k,p in [('source_hash','src/model.py'),('input_hash','input/model_input_full.csv'),('parameter_hash','input/parameters.json')]:
        assert d[k]==hashes[p],(f,k)
    mm,base=reconstruct(d)
    assert x.size==mm.n
    re=m.residual(mm,x)
    phys=0.;err=0.;dispatch_err=0.;dims_match=list(mm.A.shape)==d['dimensions'][:2]
    if len(base)==2:
        for bb,xx in zip(base,[x[:base[0].n],x[base[0].n:]]):phys=max(phys,max(m.physical(bb,xx).values()))
    else:
        bb=base[0]
        ss=m.summarize(bb,x);phys=max(ss['independent_physical_residual'].values())
        for k,v in d['summary'].items():
            if isinstance(v,(int,float)) and k in ss:
                err=max(err,abs(ss[k]-v)/max(1.,abs(v)))
        disp=f.with_name('dispatch.csv.gz')
        if disp.exists():
            df=pd.read_csv(disp);assert len(df)==8760 and df.datetime.astype(str).equals(m.X0.datetime.astype(str))
            for k,i in bb.idx.items():
                if len(i)==8760:
                    if k not in df:raise ValueError((f,k))
                    dispatch_err=max(dispatch_err,float(np.max(abs(df[k].to_numpy()-x[i]))))
    # Unresolved/incumbent-only attempts are preserved, not certified by storage integrity.
    accepted=cl in {'NEW_CERTIFIED','PROVEN_FEASIBLE','REUSED_CERTIFIED_WITNESS','ARCHIVE_FEASIBLE_WITNESS','GAP_CERTIFIED_1E4'}
    # Dispatch CSV precision is checked independently. Row caps may differ by floating-point roundoff.
    ok=bool(dims_match and re['pass_'] and phys<=1e-5 and err<=1e-7 and dispatch_err<=1e-7)
    return dict(path=f.relative_to(ROOT).as_posix(),classification=cl,accepted_attempt=accepted,matrix_dimensions_match=dims_match,row_max=re['row_max'],bound_max=re['bound_max'],integer_max=re['integer_max'],physical_max=phys,summary_relative_error=err,dispatch_absolute_error=dispatch_err,check_pass=ok)

def check_processed():
    p=ROOT/'processed_data'
    expected={'core25_cross_evidence.csv':25,'hard_service_50.csv':50,'epsilon_all_tested_extrema_78.csv':78,'epsilon_pair_ranges_39.csv':39,'relative_penalty_55_normalized.csv':55,'priority_lex_all_30_stages.csv':30,'priority_lex_final_10.csv':10,'equal_service_recovery_20.csv':20,'matched_high_burden_sensitivity_4.csv':4,'sensitivity_analytical_proofs_3.csv':3,'figS1_new_121_hour_data.csv':484,'Data_S1_Final_Annual_Profiles.csv':8760}
    for name,n in expected.items():assert len(pd.read_csv(p/name))==n,name
    # Validate lower bounds using physical analytical certificate quantities.
    df=pd.read_csv(p/'sensitivity_analytical_proofs_3.csv')
    assert np.allclose(df.cumulative_overload_m3-df.storage_margin_m3-df.guard_m3,df.lower_bound_m3,atol=1e-7,rtol=0) and (df.lower_bound_m3>df.guard_m3).all()
    # Verify all 3 saved paired common witnesses as feasible, equal RO sizes.
    for f in sorted((ROOT/'witnesses').glob('COMMON_WITNESS_*.npz')):
        case=f.stem.replace('COMMON_WITNESS_','')
        with np.load(f,allow_pickle=False) as z:
            rs=[]
            for form in ['C1','C2']:
                mm=m.build(case,form);x=z[form];assert m.residual(mm,x)['pass_'] and max(m.physical(mm,x).values())<=1e-5
                rs.append(float(x[mm.idx['K_RO']][0]))
            assert abs(rs[0]-rs[1])<=1e-8
    return expected

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--report',type=Path,default=None);args=parser.parse_args()
    hashes={p:digest(ROOT/'frozen_model'/p) for p in ['src/model.py','input/model_input_full.csv','input/parameters.json']}
    print('Byte-exact provenance:',check_provenance(),flush=True)
    print('Processed evidence and common witness checks:',check_processed(),flush=True)
    files=sorted((ROOT/'raw_evidence').rglob('solution.npz'))
    assert len(files)==239
    results=[]
    for i,f in enumerate(files,1):
        try:r=check_vector(f)
        except Exception as exc:r=dict(path=f.relative_to(ROOT).as_posix(),classification=read(f.with_name('result.json')).get('classification'),accepted_attempt=True,check_pass=False,error=repr(exc))
        results.append(r)
        if not r['check_pass']: print('CHECK',i,r,flush=True)
        if i%25==0 or i==len(files): print('Saved vectors checked',i,'/',len(files),flush=True)
    bad=[r for r in results if r['accepted_attempt'] and not r['check_pass']]
    out={'saved_vectors':len(results),'passed':sum(r['check_pass'] for r in results),'accepted_attempts':sum(r['accepted_attempt'] for r in results),'accepted_attempt_failures':len(bad),'other_attempts':sum(not r['accepted_attempt'] for r in results),'classifications':dict(Counter(r['classification'] for r in results)),'solver_calls':0,'checks':results}
    if args.report:args.report.write_text(json.dumps(out,indent=2),encoding='utf-8')
    print({k:v for k,v in out.items() if k!='checks'},flush=True)
    sys.exit(bool(bad))
