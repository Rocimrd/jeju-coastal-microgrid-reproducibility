"""Optionally rerun one saved numerical record with IBM ILOG CPLEX 22.1.2.
This command performs optimization. It is separate from verify_revision.py.
"""
import argparse, json, sys
from pathlib import Path
from verify_revision import ROOT, reconstruct, read, m
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('record',type=Path,help='Path to a raw_evidence attempt result.json')
p.add_argument('--output',type=Path,required=True,help='New output directory outside the repository')
a=p.parse_args()
record=a.record.resolve()
if not record.is_relative_to(ROOT/'raw_evidence') or record.name!='result.json':
    p.error('Choose an archived raw_evidence result.json')
if a.output.resolve().is_relative_to(ROOT.parents[1]) or a.output.exists():
    p.error('Output must be a new directory outside the repository')
d=read(record)
if not d.get('meta') or d.get('backend')!='cplex' or not record.with_name('solution.npz').exists():
    p.error('Choose a numerical CPLEX attempt with an archived solution vector')
if d.get('meta',{}).get('common'):
    p.error('Paired common-RO feasibility attempts are supplied for saved-vector checks; use the archived runner to reconstruct their full workflow.')
import cplex
if not cplex.Cplex().get_version().startswith('22.1.2'):
    p.error('IBM ILOG CPLEX Optimization Studio 22.1.2 Python API is required')
mm,base=reconstruct(d)
if list(mm.A.shape)!=d['dimensions'][:2]:p.error('Matrix row/variable counts do not match original record')
kind=d['objective_kind'];s=d['settings'];a.output.mkdir(parents=True)
x,out=m.solve(mm,mm.obj(kind),backend='cplex',limit=s['time_limit'],gap=s['mipgap'],absgap=s['absmipgap'],log=a.output/'solver.log')
m.save(a.output,mm,x,out,kind,{'archived_record':record.relative_to(ROOT).as_posix(),'archived_classification':d['classification'],'archived_incumbent':d.get('incumbent')})
print(json.dumps({'solver_status':out['solver_status'],'incumbent':out['incumbent'],'archived_incumbent':d.get('incumbent'),'best_bound':out['best_bound'],'residual':out['residual']},indent=2))
