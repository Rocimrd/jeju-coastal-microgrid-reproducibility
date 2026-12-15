"""Independent feasibility screen. Relaxation infeasibility is a separate solver
finding; feasible LPs count only after reconstructed binary dispatch passes all rows.
No CPLEX run is claimed. Uses time-limited LP; mathematical bounds independently retained.
"""
from model import *
import argparse

def cyclic_bound(d,storage):
    from collections import deque
    n=len(d);pref=0.;q=deque([(0,0.)]);best=0.;st=ed=0
    for j in range(1,2*n):
        pref+=d[(j-1)%n]
        while q and q[0][0]<j-n:q.popleft()
        if not q:break
        i,b=q[0]
        if pref-b>best:best=pref-b;st=i;ed=j
        if j<n:
            while q and q[-1][1]>=pref:q.pop()
            q.append((j,pref))
    return max(0.,float(sum(d)),best-storage),st,ed

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--time-limit',type=float,default=15);ap.add_argument('--output',type=pathlib.Path,default=ROOT/'evidence'/'hard_precheck');ap.add_argument('--cases',nargs='*',default=ALL);a=ap.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    records=[]
    for i,case in enumerate(a.cases,1):
        print(f'[{i}/{len(a.cases)}] {case}',flush=True);k=cap(case);m=build(case,'C3',fixed=k,hard=True);d=m.d;lb,st,ed=cyclic_bound(d['water']+.013*d['hydrogen']-k[4],.9*k[5]+.013*.95*k[7]);extra=dict(physical_lower_bound_m3=lb,interval_start=int(st),interval_end_exclusive=int(ed),portfolio='ARCHIVE_TIGHT_BASE_C2')
        if lb>1e-5:
            result=dict(case=case,backend='analytic',solver_status='NOT_RUN',classification='ANALYTIC_INFEASIBLE',runtime_s=0,**extra);save(a.output/case,m,None,result,'feasible')
        elif case==L:
            x=witness_from_dispatch(m,pd.read_csv(ROOT/'archive/base_fixed_capacity_re_evaluation.csv'),k);r=residual(m,x);ss=summarize(m,x);assert r['pass_'] and max(ss['water_shortage'],ss['hydrogen_shortage'])<=.001
            result=dict(case=case,backend='archive',solver_status='NOT_RUN',classification='ARCHIVE_FEASIBLE_WITNESS',runtime_s=0,residual=r,**extra);save(a.output/case,m,x,result,'feasible')
        else:
            x,o=solve(m,m.obj('feasible'),backend='lp',limit=a.time_limit)
            cl='UNRESOLVED'
            if o['solver_status']=='LP_INFEASIBLE':cl='LP_INFEASIBLE_REPORTED'
            elif x is not None:
                y=repair_modes(m,x);r=residual(m,y);ss=summarize(m,y)
                if r['pass_'] and max(ss['water_shortage'],ss['hydrogen_shortage'])<=.001:cl='NEW_FEASIBLE_WITNESS';x=y
                else:cl='RELAXED_WITNESS_ONLY'
                o['integer_witness_residual']=r
            result=dict(case=case,classification=cl,**o,**extra);save(a.output/case,m,x,result,'feasible')
        records.append(result);print(result['classification'],f"{result['runtime_s']:.1f}s",flush=True)
        pd.DataFrame(records).to_csv(a.output/'summary.csv',index=False)
    print(pd.Series([r['classification'] for r in records]).value_counts(),flush=True)
if __name__=='__main__':main()
