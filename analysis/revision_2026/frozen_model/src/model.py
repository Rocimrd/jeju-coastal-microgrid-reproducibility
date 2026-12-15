"""Matrix implementation of submitted C++ model; no implicit change to input or accounting.
CPLEX Python API production backend, independent SciPy HiGHS LP/MIP for QA.
Every result is saved with full-precision vector and independent residuals.
"""
from __future__ import annotations
import copy, hashlib, json, math, pathlib, time
from dataclasses import dataclass
import numpy as np
import pandas as pd
from scipy import sparse as sp
from scipy.optimize import milp, linprog, Bounds, LinearConstraint
ROOT=pathlib.Path(__file__).resolve().parents[1]
KS=['K_PV','K_WT','K_BESS_P','K_BESS_E','K_RO','K_Wtank','K_EL','K_H2','K_FC']
KF=['K_PV_max_MW','K_WT_max_MW','K_BESS_P_max_MW','K_BESS_E_max_MWh','K_RO_max_m3_h','K_Wtank_max_m3','K_EL_max_MW','K_H2_max_kg','K_FC_max_MW']
V=['Ppv','Ppv_cur','Pwt','Pwt_cur','PDG','Pgin','Pgout','PBch','PBdis','EB','PRO','WRO','SW','Wsh','PEL','HEL','WEL','PFC','HFC','Hserv','Hsh','SH','uGrid','uBess','uHess']
DCOLS=['Ppv_MW','Ppv_cur_MW','Pwt_MW','Pwt_cur_MW','PDG_MW','Pgin_MW','Pgout_MW','PBch_MW','PBdis_MW','EB_MWh','PRO_MW','WRO_m3_h','SW_m3','Wsh_m3_h','PEL_MW','HEL_kg_h','WEL_m3_h','PFC_MW','HFC_kg_h','H2_served_kg_h','H2_shortage_kg_h','SH_kg']
P0=json.loads((ROOT/'input/parameters.json').read_text())
X0=pd.read_csv(ROOT/'input/model_input_full.csv',encoding='utf-8-sig')
assert len(X0)==8760 and X0.delta_t_h.eq(1).all() and X0.omega.eq(1).all()
assert np.allclose(X0.price_grid_out_USD_kWh,.8*X0.price_grid_in_USD_kWh,atol=1e-12,rtol=0)
assert np.allclose(X0.price_grid_in_USD_kWh,X0.SMP_KRW_kWh/1422,atol=1e-12,rtol=0)
assert pd.to_datetime(X0.datetime).diff().iloc[1:].eq(pd.Timedelta(hours=1)).all()
BASE={(a['case'],a['form']):a for a in json.loads((ROOT/'archive/tight_base.json').read_text())}
CORE=pd.read_csv(ROOT/'archive/coupling_grid.csv')
AUD=pd.read_csv(ROOT/'archive/RO_AUDIT_ALL_RUNS.csv')
ALL=[f'W{w:03}-H{h:05}' for w in [50,75,100,125,150] for h in [1000,3000,5000,8000,10000]]
L,T,H='W100-H01000','W050-H05000','W050-H08000'

def cap(case,form='C2'): return np.array([BASE[case,form][k] for k in KS])
def digest(p):return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()
def case_nums(case):return int(case[1:4]),int(case[6:])

def profiles(case):
    w,h=case_nums(case); x=X0
    return dict(load=x.P_load_MG_MW.to_numpy(),water=x.W_load_adj_m3_h.to_numpy()*w/100,hydrogen=x.H2_load_adj_kg_h.to_numpy()*h/1000,pv=x.phi_pv.to_numpy(),wt=x.phi_wt.to_numpy(),buy=x.price_grid_in_USD_kWh.to_numpy()*1000,sell=x.price_grid_out_USD_kWh.to_numpy()*1000,gamma=x.gamma_grid_tCO2eq_MWh.to_numpy())

def crf(r,n):return r/(1-(1+r)**-n)
class Builder:
    def __init__(self):self.lb=[];self.ub=[];self.intg=[];self.indices={};self.n=0;self.nr=0;self.r=[];self.c=[];self.v=[];self.rl=[];self.ru=[]
    def var(self,name,n,lb=0.,ub=np.inf,integer=0):
        assert name not in self.indices
        a=np.arange(self.n,self.n+n,dtype=np.int32);self.n+=n;self.indices[name]=a
        self.lb.append(np.broadcast_to(lb,(n,)).astype(float).copy());self.ub.append(np.broadcast_to(ub,(n,)).astype(float).copy());self.intg.append(np.full(n,integer,dtype=np.int8));return a
    def row(self,terms,lo=-np.inf,hi=np.inf,n=None):
        if n is None:n=max([np.size(i) for i,v in terms]+[np.size(lo),np.size(hi)])
        r=np.arange(self.nr,self.nr+n,dtype=np.int32);self.nr+=n
        for idx,value in terms:
            self.r.append(r);self.c.append(np.broadcast_to(idx,(n,)).astype(np.int32));self.v.append(np.broadcast_to(value,(n,)).astype(float))
        self.rl.append(np.broadcast_to(lo,(n,)).astype(float));self.ru.append(np.broadcast_to(hi,(n,)).astype(float))
    def eq(self,terms,b=0,n=None):self.row(terms,b,b,n)
    def le(self,terms,b=0,n=None):self.row(terms,-np.inf,b,n)
    def mat(self):
        A=sp.coo_matrix((np.concatenate(self.v),(np.concatenate(self.r),np.concatenate(self.c))),shape=(self.nr,self.n)).tocsr();A.eliminate_zeros();return A,np.concatenate(self.rl),np.concatenate(self.ru),np.concatenate(self.lb),np.concatenate(self.ub),np.concatenate(self.intg)
@dataclass
class Model:
    A:object;rl:np.ndarray;ru:np.ndarray;lb:np.ndarray;ub:np.ndarray;integer:np.ndarray;idx:dict;components:dict;d:dict;meta:dict
    @property
    def n(self):return self.lb.size
    @property
    def syscost(self):return sum(v for k,v in self.components.items() if k not in ('water_penalty','hydrogen_penalty','initial_capex'))
    @property
    def economic(self):return self.syscost+self.components['water_penalty']+self.components['hydrogen_penalty']
    def obj(self,kind):
        if kind=='economic':return self.economic
        if kind=='syscost':return self.syscost
        if kind=='feasible':return np.zeros(self.n)
        v=np.zeros(self.n)
        if kind in ('minro','maxro'):v[self.idx['K_RO']]=1 if kind=='minro' else -1
        elif kind=='water':v[self.idx['Wsh']]=1
        elif kind=='hydrogen':v[self.idx['Hsh']]=1
        elif kind=='multiplier':v[self.idx['multiplier']]=1
        else:raise ValueError(kind)
        return v
    def with_rows(self,rows):
        if not rows:return self
        m=copy.copy(self);m.A=sp.vstack([self.A]+[sp.csr_matrix(v.reshape(1,-1)) for v,lo,hi in rows],format='csr');m.rl=np.r_[self.rl,[lo for v,lo,hi in rows]];m.ru=np.r_[self.ru,[hi for v,lo,hi in rows]];return m

def build(case,form='C1',fixed=None,hard=False,cw=100.,ch=2500.,tank_price=80.,pcc=1.5,ro_case='O0',el=49.9,bess_eta=.95,dg_curve=False,augment=None):
    assert form in ('C1','C2','C3') and (form!='C3' or fixed is not None)
    if augment and (form!='C3' or not hard):raise ValueError('augment requires hard C3')
    p=copy.deepcopy(P0);d=profiles(case);n=len(d['load']);b=Builder();z=p['capacity_bounds'];bounds=np.array([z[k] for k in KF],float)
    low=np.zeros(9);up=bounds.copy()
    if fixed is not None:
        fixed=np.asarray(fixed,float);assert fixed.shape==(9,) and np.all(fixed>=-1e-8) and np.all(fixed<=bounds+1e-8)
        low=fixed.copy();up=fixed.copy()
        if augment in ('tank-only','equal','independent'):up[5]=bounds[5]
        if augment in ('ro-only','equal','independent'):up[4]=bounds[4]
    for i,k in enumerate(KS):b.var(k,1,low[i],up[i])
    ub={'PDG':2.,'Pgin':pcc,'Pgout':pcc,'PBch':up[2],'PBdis':up[2],'EB':up[3],'WRO':up[4],'SW':up[5],'Wsh':np.zeros(n) if hard else d['water'],'PEL':up[6],'PFC':up[8],'Hsh':np.zeros(n) if hard else d['hydrogen'],'SH':up[7]}
    for name in V:b.var(name,n,ub=1 if name.startswith('u') else ub.get(name,np.inf),integer=int(name.startswith('u')))
    I=b.indices;v=lambda x:I[x]
    # These reproduce S1/S6-S10 and main Eq. (4)-(6); tighten Big-M by known capacity upper bounds only.
    b.le([(v('K_BESS_P'),p['bess']['duration_min_h']),(v('K_BESS_E'),-1)])
    b.le([(v('K_BESS_E'),1),(v('K_BESS_P'),-p['bess']['duration_max_h'])])
    b.eq([(v('Ppv'),1),(v('Ppv_cur'),1),(v('K_PV'),-d['pv'])]);b.eq([(v('Pwt'),1),(v('Pwt_cur'),1),(v('K_WT'),-d['wt'])])
    for a,c,u,ma,mc in [('Pgin','Pgout','uGrid',pcc,pcc),('PBch','PBdis','uBess',up[2],up[2]),('PEL','PFC','uHess',up[6],up[8])]:
        b.le([(v(a),1),(v(u),-ma)]);b.le([(v(c),1),(v(u),mc)],mc)
    for a,k in [('PBch','K_BESS_P'),('PBdis','K_BESS_P'),('WRO','K_RO'),('PEL','K_EL'),('PFC','K_FC')]:b.le([(v(a),1),(v(k),-1)])
    sec=p['ro']['SEC_kWh_per_m3']/1000
    if ro_case=='O0':b.eq([(v('PRO'),1),(v('WRO'),-sec)])
    else:
        # cyclic status; separate time-averaged net permeate from startup equivalent electrical use
        alpha,U,delta,m={'O1':(.10,3,0,1),'O2':(.25,3,0,1),'O3':(.25,3,.25,1),'O4':(.25,3,.25,2),'RELAX':(0,1,0,1)}[ro_case]
        qs=[];zs=[]
        for j in range(m):
            u=b.var(f'ro_u{j}',n,ub=1,integer=1);s=b.var(f'ro_s{j}',n,ub=1,integer=1);stop=b.var(f'ro_d{j}',n,ub=1,integer=1);y=b.var(f'ro_y{j}',n,ub=up[4]/m);zz=b.var(f'ro_z{j}',n,ub=up[4]/m);q=b.var(f'ro_q{j}',n,ub=up[4]/m);M=up[4]/m
            b.eq([(u,1),(np.roll(u,1),-1),(s,-1),(stop,1)]);b.le([(s,1),(stop,1)],1)
            b.le([(np.roll(s,i),1) for i in range(U)]+[(u,-1)])
            for x,binary in [(y,u),(zz,s)]:
                b.le([(x,1),(v('K_RO'),-1/m)]);b.le([(x,1),(binary,-M)]);b.le([(x,-1),(v('K_RO'),1/m),(binary,M)],M)
            b.le([(q,1),(y,-1),(zz,delta)]);b.le([(q,-1),(y,alpha),(zz,-alpha*delta)])
            qs.append(q);zs.append(zz)
        b.eq([(v('WRO'),1)]+[(q,-1) for q in qs]);b.eq([(v('PRO'),1),(v('WRO'),-sec)]+[(zz,-sec*delta) for zz in zs])
    rho=p['electrolyzer']['rho_EL_m3_per_kgH2'];fc=p['fuel_cell']['kappa_FC_kWh_per_kgH2']/1000
    b.eq([(v('PEL'),1),(v('HEL'),-el/1000)]);b.eq([(v('WEL'),1),(v('HEL'),-rho)]);b.eq([(v('PFC'),1),(v('HFC'),-fc)]);b.eq([(v('Hserv'),1),(v('Hsh'),1)],d['hydrogen'])
    b.eq([(v(a),1) for a in ['Ppv','Pwt','PDG','Pgin','PBdis','PFC']]+[(v(a),-1) for a in ['PBch','PRO','PEL','Pgout']],d['load'])
    for st,k,smin,smax,s0,terms,rhs in [
        ('EB','K_BESS_E',p['bess']['soc_min'],p['bess']['soc_max'],p['bess']['soc_initial'],[('PBch',-bess_eta),('PBdis',1/bess_eta)],np.zeros(n)),
        ('SW','K_Wtank',p['water_tank']['level_min'],p['water_tank']['level_max'],p['water_tank']['level_initial'],[('WRO',-1),('Wsh',-1)]+([('WEL',1)] if form!='C2' else []),-d['water']),
        ('SH','K_H2',p['h2_tank']['level_min'],p['h2_tank']['level_max'],p['h2_tank']['level_initial'],[('HEL',-1),('HFC',1),('Hserv',1)],np.zeros(n))]:
        b.le([(v(st),1),(v(k),-smax)]);b.le([(v(st),-1),(v(k),smin)])
        b.eq([(v(st)[0],1),(v(k),-s0)]+[(v(a)[0],c) for a,c in terms],rhs[0]);b.eq([(v(st)[1:],1),(v(st)[:-1],-1)]+[(v(a)[1:],c) for a,c in terms],rhs[1:]);b.eq([(v(st)[-1],1),(v(k),-s0)])
    if augment=='equal':
        assert fixed[4]>0 and fixed[5]>0
        mm=b.var('multiplier',1,1,min(bounds[4]/fixed[4],bounds[5]/fixed[5]));b.eq([(v('K_RO'),1),(mm,-fixed[4])]);b.eq([(v('K_Wtank'),1),(mm,-fixed[5])])
    if dg_curve:
        # exact disjunctive interpolation on 3 adjacent on segments; off=0
        fuels=[178.5,293.2,403.7,520.8]; x=[.5,1,1.5,2];bits=[];fractions=[]
        f=b.var('DG_fuel_L_h',n,ub=520.8)
        for j in range(3):
            y=b.var(f'dg_b{j}',n,ub=1,integer=1);s=b.var(f'dg_s{j}',n,ub=1);b.le([(s,1),(y,-1)]);bits.append(y);fractions.append(s)
        b.le([(y,1) for y in bits],1);b.eq([(v('PDG'),1)]+[(y,-x[j]) for j,y in enumerate(bits)]+[(s,-.5) for s in fractions]);b.eq([(f,1)]+[(y,-fuels[j]) for j,y in enumerate(bits)]+[(s,-(fuels[j+1]-fuels[j])) for j,s in enumerate(fractions)])
    A,rl,ru,lb,upper,integer=b.mat()
    components={k:np.zeros(b.n) for k in ['initial_capex','annual_capex','fixed_om','net_grid','diesel','variable_om','carbon','water_penalty','hydrogen_penalty']}
    def setc(c,k,coef):components[c][v(k)]=coef
    r=p['finance']['discount_rate']
    bp=1000*p['bess']['power_capex_USD_per_kW'];be=1000*p['bess']['energy_capex_USD_per_kWh'];rocp=p['ro']['capex_USD_per_m3_h'];elcp=1000*p['electrolyzer']['capex_USD_per_kW'];hcp=p['h2_tank']['capex_USD_per_kgH2']
    specs=[('pv',1000*p['pv']['capex_USD_per_kW'],1000*p['pv']['fixed_om_USD_per_kW_yr']),('wind',1000*p['wind']['capex_USD_per_kW'],1000*p['wind']['fixed_om_USD_per_kW_yr']),('bess',bp,p['bess']['fixed_om_fraction_of_capex_per_yr']*bp),('bess',be,p['bess']['fixed_om_fraction_of_capex_per_yr']*be),('ro',rocp,p['ro']['fixed_om_fraction_of_capex_per_yr']*rocp),('water_tank',tank_price,p['water_tank']['fixed_om_fraction_of_capex_per_yr']*tank_price),('electrolyzer',elcp,p['electrolyzer']['fixed_om_fraction_of_capex_per_yr']*elcp),('h2_tank',hcp,p['h2_tank']['fixed_om_fraction_of_capex_per_yr']*hcp),('fuel_cell',1000*p['fuel_cell']['capex_USD_per_kW'],1000*p['fuel_cell']['fixed_om_USD_per_kW_yr'])]
    for k,(s,cp,fom) in zip(KS,specs):
        setc('initial_capex',k,cp);setc('annual_capex',k,cp*crf(r,p[s]['lifetime_yr']));setc('fixed_om',k,fom)
    setc('net_grid','Pgin',d['buy']);setc('net_grid','Pgout',-d['sell']);setc('carbon','Pgin',150*d['gamma'])
    if dg_curve:
        setc('diesel','DG_fuel_L_h',p['diesel']['diesel_fuel_price_KRW_per_L']/p['diesel']['exchange_rate_KRW_per_USD']);setc('carbon','DG_fuel_L_h',150*p['diesel']['emission_factor_tCO2_per_MWh']/(1000*p['diesel']['diesel_specific_fuel_consumption_L_per_kWh']))
    else:
        setc('diesel','PDG',1000*p['diesel']['variable_cost_USD_per_kWh']);setc('carbon','PDG',150*p['diesel']['emission_factor_tCO2_per_MWh'])
    for a,c in [('Ppv',p['pv']['variable_om_USD_per_MWh']),('Pwt',p['wind']['variable_om_USD_per_MWh']),('PBch',p['bess']['variable_om_USD_per_MWh_throughput']),('PBdis',p['bess']['variable_om_USD_per_MWh_throughput']),('WRO',p['ro']['variable_om_USD_per_m3']),('PFC',p['fuel_cell']['variable_om_USD_per_MWh'])]:setc('variable_om',a,c)
    setc('water_penalty','Wsh',cw);setc('hydrogen_penalty','Hsh',ch)
    return Model(A,rl,ru,lb,upper,integer,I,components,d,dict(case=case,form=form,hard=hard,cw=cw,ch=ch,tank_price=tank_price,pcc=pcc,ro_case=ro_case,el=el,bess_eta=bess_eta,dg_curve=dg_curve,augment=augment,fixed=fixed.tolist() if fixed is not None else None))

def common(a,b,cap_a,cap_b):
    A=sp.block_diag([a.A,b.A],format='csr');m=Model(A,np.r_[a.rl,b.rl],np.r_[a.ru,b.ru],np.r_[a.lb,b.lb],np.r_[a.ub,b.ub],np.r_[a.integer,b.integer],{}, {},{},dict(common=True))
    c1=np.r_[a.economic,np.zeros(b.n)];c2=np.r_[np.zeros(a.n),b.economic];e=np.zeros(m.n);e[a.idx['K_RO']]=1;e[a.n+b.idx['K_RO']]=-1
    return m.with_rows([(c1,-np.inf,cap_a),(c2,-np.inf,cap_b),(e,0,0)])

def witness_from_dispatch(m,df,k):
    x=np.zeros(m.n);assert len(df)==8760
    for key,val in zip(KS,k):x[m.idx[key]]=val
    for a,col in zip(V[:22],DCOLS):x[m.idx[a]]=df[col].to_numpy()
    return repair_modes(m,x)

def repair_modes(m,x):
    # No power-flow changes: if all complementary pairs are exclusive, reconstruct Boolean witness.
    y=x.copy()
    for a,b,u in [('Pgin','Pgout','uGrid'),('PBch','PBdis','uBess'),('PEL','PFC','uHess')]:
        if u in m.idx:y[m.idx[u]]=(y[m.idx[a]]>1e-7).astype(float)
    return y

def residual(m,x,require_integer=True):
    if x is None:return None
    a=m.A@x; vio=max(float(np.max(np.maximum(m.rl-a,0),initial=0)),float(np.max(np.maximum(a-m.ru,0),initial=0)))
    bound=max(float(np.max(np.maximum(m.lb-x,0),initial=0)),float(np.max(np.maximum(x-m.ub,0),initial=0)))
    v=x[m.integer!=0];iv=float(np.max(abs(v-np.round(v)),initial=0))
    # economic caps and lex rows may have dollar- or service-scale roundoff, separate detailed scalar checks below.
    return dict(row_max=vio,bound_max=bound,integer_max=iv,pass_=bool(vio<=1e-5 and bound<=1e-5 and (iv<=1e-6 or not require_integer)))

def physical(m,x):
    a=lambda k:x[m.idx[k]];d=m.d;p=P0
    z={}
    for name,supply,demand in [('electric',['Ppv','Pwt','PDG','Pgin','PBdis','PFC'],['PBch','PRO','PEL','Pgout'])]:z[name]=float(max(abs(sum(a(k) for k in supply)-sum(a(k) for k in demand)-d['load'])))
    for st,k,init,incr in [('EB','K_BESS_E',.5,m.meta['bess_eta']*a('PBch')-a('PBdis')/m.meta['bess_eta']),('SW','K_Wtank',.5,a('WRO')-d['water']+a('Wsh')-(a('WEL') if m.meta['form']!='C2' else 0)),('SH','K_H2',.5,a('HEL')-a('HFC')-a('Hserv'))]:
        init=init*float(a(k)[0]);z[st]=float(np.max(abs(a(st)-np.r_[init,a(st)[:-1]]-incr)));z[st+'_cyclic']=abs(float(a(st)[-1])-init)
    z['mode_overlap']=float(max(max(np.minimum(a(i),a(j))) for i,j in [('Pgin','Pgout'),('PBch','PBdis'),('PEL','PFC')]))
    z['service_balance']=float(max(abs(a('Hserv')+a('Hsh')-d['hydrogen'])))
    z['feedwater']=float(max(abs(a('WEL')-.013*a('HEL'))));z['electrolyzer']=float(max(abs(a('PEL')-m.meta['el']/1000*a('HEL'))));z['FC']=float(max(abs(a('PFC')-.01667*a('HFC'))))
    z['PV_availability']=float(np.max(abs(a('Ppv')+a('Ppv_cur')-d['pv']*a('K_PV')[0])))
    z['WT_availability']=float(np.max(abs(a('Pwt')+a('Pwt_cur')-d['wt']*a('K_WT')[0])))
    z['power_capacity_violation']=float(max(0.,np.max(a('PBch')-a('K_BESS_P')[0]),np.max(a('PBdis')-a('K_BESS_P')[0]),np.max(a('PEL')-a('K_EL')[0]),np.max(a('PFC')-a('K_FC')[0]),np.max(a('WRO')-a('K_RO')[0]),np.max(a('PDG')-2),np.max(a('Pgin')-m.meta['pcc']),np.max(a('Pgout')-m.meta['pcc'])))
    for st,k,lo,hi in [('EB','K_BESS_E',.1,.9),('SW','K_Wtank',.1,1),('SH','K_H2',.05,1)]:z[st+'_capacity_violation']=float(max(0.,np.max(lo*a(k)[0]-a(st)),np.max(a(st)-hi*a(k)[0])))
    sec=p['ro']['SEC_kWh_per_m3']/1000
    if m.meta['ro_case']=='O0':z['RO_conversion']=float(np.max(abs(a('PRO')-sec*a('WRO'))))
    else:
        alpha,U,delta,num={'O1':(.10,3,0,1),'O2':(.25,3,0,1),'O3':(.25,3,.25,1),'O4':(.25,3,.25,2),'RELAX':(0,1,0,1)}[m.meta['ro_case']];k=a('K_RO')[0]/num;qt=[];zt=[]
        for j in range(num):
            u,s,stop,y,zz,q=[a(f'ro_{t}{j}') for t in ['u','s','d','y','z','q']];qt.append(q);zt.append(zz)
            z[f'RO_train{j}_status']=float(max(np.max(abs(u-np.roll(u,1)-s+stop)),np.max(np.maximum(s+stop-1,0)),np.max(np.maximum(sum(np.roll(s,i) for i in range(U))-u,0))))
            z[f'RO_train{j}_product']=float(max(np.max(abs(y-k*u)),np.max(abs(zz-k*s))))
            z[f'RO_train{j}_production']=float(max(np.max(np.maximum(q-y+delta*zz,0)),np.max(np.maximum(alpha*(y-delta*zz)-q,0))))
        z['RO_conversion']=float(max(np.max(abs(a('WRO')-sum(qt))),np.max(abs(a('PRO')-sec*(a('WRO')+delta*sum(zt))))))
    if m.meta['dg_curve']:
        pdg=a('PDG');fl=a('DG_fuel_L_h');target=np.where(pdg>1e-7,np.interp(pdg,[.5,1,1.5,2],[178.5,293.2,403.7,520.8]),0)
        z['DG_curve']=float(max(np.max(abs(fl-target)),np.max(np.where(pdg>1e-7,np.maximum(.5-pdg,0),0))))
    if m.meta.get('fixed') is not None:
        fixed=np.asarray(m.meta['fixed']);free={'tank-only':[5],'ro-only':[4],'equal':[4,5],'independent':[4,5]}.get(m.meta['augment'],[]);z['fixed_capacity_violation']=float(max([abs(a(name)[0]-fixed[i]) for i,name in enumerate(KS) if i not in free]+[0.]))
    return z

def summarize(m,x):
    if x is None:return {}
    vals={k:float(v@x) for k,v in m.components.items()};vals['system_cost']=float(m.syscost@x);vals['economic_objective']=float(m.economic@x)
    a=lambda k:x[m.idx[k]]
    for k in KS:vals[k]=float(a(k)[0])
    for col,label,load in [('Wsh','water','water'),('Hsh','hydrogen','hydrogen')]:
        q=a(col);vals[label+'_shortage']=float(np.maximum(q,0).sum());vals[label+'_shortage_hours']=int((q>1e-5).sum());vals[label+'_shortage_ratio']=vals[label+'_shortage']/float(m.d[load].sum())
    for k in ('Pgin','Pgout','PDG','WRO','HEL','WEL','PEL','PRO','Ppv_cur','Pwt_cur'):vals[k+'_annual']=float(a(k).sum())
    vals['pcc_import_binding_hours']=int((a('Pgin')>=m.meta['pcc']-1e-5).sum());vals['pcc_export_binding_hours']=int((a('Pgout')>=m.meta['pcc']-1e-5).sum());vals['RO_at_capacity_hours']=int((a('WRO')>=a('K_RO')[0]-1e-5).sum());vals['RO_operating_hours']=int((a('WRO')>1e-5).sum());vals['RO_start_count']=sum(float(a(k).sum()) for k in m.idx if k.startswith('ro_s'))
    vals.update({'min_'+k:float(a(k).min()) for k in ('EB','SW','SH')});vals.update({'max_'+k:float(a(k).max()) for k in ('EB','SW','SH')});vals['independent_physical_residual']=physical(m,x);return vals

def solve(m,c,backend='cplex',limit=3600,gap=1e-6,absgap=1e-6,log=None):
    start=time.monotonic();c=np.asarray(c,dtype=float);x=None;bound=None;rel=None;status='UNRESOLVED';msg='';version='';settings={};reported=None
    if backend=='cplex':
        import cplex
        prob=cplex.Cplex();version=prob.get_version();p=prob.parameters
        p.timelimit.set(limit);p.threads.set(4);p.parallel.set(1);p.randomseed.set(42);p.mip.tolerances.mipgap.set(gap);p.mip.tolerances.absmipgap.set(absgap);p.mip.tolerances.integrality.set(1e-8);p.simplex.tolerances.feasibility.set(1e-8)
        settings=dict(time_limit=limit,threads=4,deterministic_parallel=1,seed=42,mipgap=gap,absmipgap=absgap,epint=p.mip.tolerances.integrality.get(),eprhs=p.simplex.tolerances.feasibility.get())
        inf=cplex.infinity
        prob.variables.add(obj=c.tolist(),lb=np.maximum(m.lb,-inf).tolist(),ub=np.minimum(m.ub,inf).tolist(),types=''.join('B' if i else 'C' for i in m.integer))
        # all model rows either equality or one-sided; preserve exact constraints.
        eq=np.isfinite(m.rl)&np.isfinite(m.ru)&(m.rl==m.ru)
        low=np.where(np.isfinite(m.rl)&~eq)[0];hi=np.where(np.isfinite(m.ru)&~eq)[0];equal=np.where(eq)[0]
        for rows,sense,rhs in [(equal,'E',m.ru),(low,'G',m.rl),(hi,'L',m.ru)]:
            for pos in range(0,len(rows),10000):
                rr=rows[pos:pos+10000];A=m.A[rr];pairs=[cplex.SparsePair(ind=A.indices[A.indptr[i]:A.indptr[i+1]].tolist(),val=A.data[A.indptr[i]:A.indptr[i+1]].tolist()) for i in range(A.shape[0])];prob.linear_constraints.add(lin_expr=pairs,senses=sense*len(rr),rhs=rhs[rr].tolist())
        prob.objective.set_sense(prob.objective.sense.minimize)
        with open(log,'w',encoding='utf-8') if log else open(pathlib.Path.cwd()/'cplex_temp.log','w',encoding='utf-8') as f:
            prob.set_log_stream(f);prob.set_results_stream(f);prob.set_warning_stream(f);prob.set_error_stream(f);prob.solve();st=prob.solution.get_status();msg=prob.solution.get_status_string(st)
            if prob.solution.is_primal_feasible():x=np.asarray(prob.solution.get_values());reported=float(prob.solution.get_objective_value());bound=float(prob.solution.MIP.get_best_objective());rel=float(prob.solution.MIP.get_mip_relative_gap())
            if st in (3,103):status='PROVEN_INFEASIBLE'
            elif x is not None:status='OPTIMAL' if st in (1,101,102) else 'INCUMBENT_ONLY'
        prob.end()
    elif backend=='lp':
        import scipy
        version='SciPy '+scipy.__version__;settings={'time_limit':limit,'integrality_relaxed':True}
        eq=np.isfinite(m.rl)&np.isfinite(m.ru)&(m.rl==m.ru);low=np.isfinite(m.rl)&~eq;hi=np.isfinite(m.ru)&~eq
        Aeq=m.A[eq];Aub=sp.vstack([m.A[hi],-m.A[low]],format='csr');res=linprog(c,A_ub=Aub,b_ub=np.r_[m.ru[hi],-m.rl[low]],A_eq=Aeq,b_eq=m.ru[eq],bounds=np.column_stack([m.lb,m.ub]),method='highs',options={'time_limit':limit,'primal_feasibility_tolerance':1e-8,'dual_feasibility_tolerance':1e-8});msg=res.message
        if res.status==2:status='LP_INFEASIBLE'
        elif res.x is not None:x=res.x;reported=float(res.fun);status='LP_OPTIMAL' if res.status==0 else 'LP_INCUMBENT';bound=float(c@x) if res.status==0 else None
    elif backend=='highs':
        import scipy
        version='SciPy '+scipy.__version__;settings={'time_limit':limit,'mipgap':gap,'backend':'scipy.milp'};res=milp(c,integrality=m.integer,bounds=Bounds(m.lb,m.ub),constraints=LinearConstraint(m.A,m.rl,m.ru),options={'time_limit':limit,'mip_rel_gap':gap});msg=res.message
        if res.status==2:status='PROVEN_INFEASIBLE'
        elif res.x is not None:x=res.x;reported=float(res.fun);status='OPTIMAL' if res.status==0 else 'INCUMBENT_ONLY';bound=getattr(res,'mip_dual_bound',None);rel=getattr(res,'mip_gap',None)
    else:raise ValueError(backend)
    out=dict(backend=backend,version=version,settings=settings,solver_status=status,message=msg,runtime_s=time.monotonic()-start,incumbent=None if x is None else float(c@x),solver_reported_objective=reported,objective_rebuild_error=None if x is None or reported is None else float(abs(c@x-reported)),best_bound=None if bound is None or not math.isfinite(bound) else float(bound),relative_gap=None if rel is None or not math.isfinite(rel) else float(rel),residual=residual(m,x,backend!='lp'))
    return x,out

def save(root,m,x,out,kind,extra=None):
    root=pathlib.Path(root);root.mkdir(parents=True,exist_ok=True);out=dict(out,**{'objective_kind':kind,'meta':m.meta,'dimensions':[int(m.A.shape[0]),int(m.A.shape[1]),int(m.A.nnz)],'source_hash':digest(__file__),'input_hash':digest(ROOT/'input/model_input_full.csv'),'parameter_hash':digest(ROOT/'input/parameters.json')});out.update(extra or {})
    if x is not None:
        np.savez_compressed(root/'solution.npz',x=x)
        if m.idx:
            out['summary']=summarize(m,x);df=pd.DataFrame({'datetime':X0.datetime,**{a:x[i] for a,i in m.idx.items() if len(i)==8760}});df.to_csv(root/'dispatch.csv.gz',index=False,compression='gzip',float_format='%.17g')
    (root/'result.json.tmp').write_text(json.dumps(out,indent=2,allow_nan=False));(root/'result.json.tmp').replace(root/'result.json');return out
