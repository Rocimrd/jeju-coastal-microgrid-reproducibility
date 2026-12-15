"""Conservative annual water-equivalent network-flow shortage lower bound.
Original MILP's water/H inventory network (electricity relaxed, disposal paths dropped).
All arc capacities are rounded UP to litres, preserving an OUTER relaxation.
Any original schedule's delivered water-equivalent service + prescribed final usable stocks
can be routed as a flow after decomposing and discarding FC-consumption paths.
Max-flow/min-cut theorem => max possible served-equivalent upper bound; no negative claim
when bound <= 0. Includes initial/terminal states and EL throughput.
"""
from model import *
from scipy.sparse.csgraph import maximum_flow

def bound(case):
    k=cap(case);d=profiles(case);n=len(d['load']);scale=1000.;rho=.013;W=np.arange(n);H=W+n;src=2*n;sink=src+1
    wi=.4*k[5];hi=.45*rho*k[7];wm=.9*k[5];hm=.95*rho*k[7];el=rho*k[6]*1000/49.9
    r=[];c=[];v=[]
    def arcs(a,b,cap):
        count=max(np.size(a),np.size(b),np.size(cap));r.extend(np.broadcast_to(a,(count,)).tolist());c.extend(np.broadcast_to(b,(count,)).tolist());v.extend(np.ceil(np.broadcast_to(cap,(count,))*scale+1e-8).astype(np.int64).tolist())
    # initial water supply enters first hour, combined with first RO output to avoid parallel edges
    ro=np.full(n,k[4]);ro[0]+=wi;arcs(src,W,ro);arcs(src,H[0],hi)
    arcs(W[:-1],W[1:],wm);arcs(H[:-1],H[1:],hm);arcs(W,H,el)
    wd=d['water'].copy();hd=rho*d['hydrogen'];wd[-1]+=wi;hd[-1]+=hi;arcs(W,sink,wd);arcs(H,sink,hd)
    g=sp.csr_matrix((np.array(v,np.int64),(r,c)),shape=(2*n+2,2*n+2)); assert int(g[:,sink].sum())<2**31
    f=maximum_flow(g,src,sink,method='dinic');value=float(f.flow_value)/scale
    # Check independently the integer min-cut capacity equals returned max-flow value.
    residual=(g-f.flow).tocsr();residual.eliminate_zeros();seen=np.zeros(g.shape[0],bool);seen[src]=True;stack=[src]
    while stack:
        a=stack.pop();ii=residual.indices[residual.indptr[a]:residual.indptr[a+1]];vv=residual.data[residual.indptr[a]:residual.indptr[a+1]]
        for b in ii[vv>0]:
            if not seen[b]:seen[b]=True;stack.append(int(b))
    assert not seen[sink]
    cut=int(g[seen,:][:,~seen].sum());assert cut==f.flow_value,(cut,f.flow_value)
    total=float(wd.sum()+hd.sum());lb=max(0.,total-value)
    return dict(case=case,portfolio='ARCHIVE_TIGHT_BASE_C2',annual_demand_water_equivalent_plus_final_usable_stock_m3=total,integer_max_flow_litres=int(f.flow_value),verified_min_cut_litres=cut,lower_bound_m3=lb,classification='ANALYTIC_INFEASIBLE_NETWORK' if lb>1e-5 else 'UNRESOLVED_BY_NETWORK',start_water_usable_m3=wi,start_H2_water_equivalent_m3=hi,el_water_equivalent_limit_m3_h=el)

if __name__=='__main__':
    rows=[]
    for c in ALL:
        t=time.monotonic();z=bound(c);z['runtime_s']=time.monotonic()-t;rows.append(z);print(c,z['lower_bound_m3'],z['runtime_s'],flush=True)
    pd.DataFrame(rows).to_csv(ROOT/'evidence'/'network_bound_25.csv',index=False)
    print(pd.Series([x['classification'] for x in rows]).value_counts())
