"""Preserve connectivity; constrain structural runs parallel to U or V."""
import numpy as np

def align(uv,edges,degrees=9,minimum=0):
    result=np.array(uv,float,copy=True)
    if not len(edges):return result
    a,b=np.asarray(edges).T
    delta=uv[b]-uv[a]
    lengths=np.maximum(np.linalg.norm(delta,axis=1),1e-13)
    weights=(np.median(lengths)/lengths).clip(.03,50)
    for axis in range(2):
        eligible=(abs(delta[:,axis])<np.sin(np.deg2rad(degrees))*lengths)
        if not eligible.any():continue
        # Equality groups give exact parallelism even on chains of many short edges.
        parent=list(range(len(uv)))
        def root(i):
            while parent[i]!=i:
                parent[i]=parent[parent[i]]
                i=parent[i]
            return i
        for u,v in zip(a[eligible],b[eligible]):
            parent[root(u)]=root(v)
        ids=np.array([root(i) for i in range(len(parent))])
        if minimum:
            span=np.bincount(ids[a[eligible]],lengths[eligible],minlength=len(uv))
            ids=np.where(span[ids]>=minimum*lengths.max(),ids,np.arange(len(ids)))
        _,idx=np.unique(ids,return_inverse=True)
        idx=idx.ravel()
        if len(np.unique(idx))==len(uv):continue
        p,q=idx[a],idx[b]
        n=idx.max()+1
        def scatter(t):
            return np.bincount(q,t,minlength=n)-np.bincount(p,t,minlength=n)
        mass=np.bincount(idx)
        diag=.015*mass+np.bincount(p,weights,minlength=n)+np.bincount(q,weights,minlength=n)
        def mv(y):
            return .015*mass*y+scatter(weights*(y[q]-y[p]))
        source=uv[:,axis]
        x=np.bincount(idx,source)/mass
        residual=scatter(weights*delta[:,axis])+.015*mass*x-mv(x)
        d=residual/diag
        value=residual@d
        for _ in range(64):
            if value<1e-22:break
            m=mv(d)
            alpha=value/max(d@m,1e-30)
            x+=alpha*d
            residual-=alpha*m
            z=residual/diag
            new=residual@z
            d=z+(new/value)*d
            value=new
        result[:,axis]=x[idx]
    return result

def straighten(s,c,debug=False):
    if c.fail:return c
    uv,idx=np.unique(c.uv,axis=0,return_inverse=True)
    idx=idx.ravel()
    nxt=np.arange(1,len(idx)+1)
    ends=np.cumsum([len(s.faces[i]) for i in c.ids])
    nxt[ends-1]=np.r_[0,ends[:-1]]
    edges=np.unique(np.sort(np.column_stack((idx,idx[nxt])),axis=1),axis=0)
    a,b=edges.T
    length=np.linalg.norm(uv[b]-uv[a],axis=1)
    def quality(x):
        d=abs(x[b]-x[a])
        return np.sum(length[d.min(1)<1e-7*length])/length.sum()
    best=c
    score=quality(uv)
    if score>.99999:return c
    # Align the dominant direction on irregular caps when box fitting chose a diagonal.
    if score<.48:
        v=uv[b]-uv[a]
        z=uv[:,0]+1j*uv[:,1]
        for i in length.argsort()[-5:]:
            rot=z*np.exp(-1j*np.arctan2(v[i,1],v[i,0]))
            candidate=np.column_stack((rot.real,rot.imag))
            q=quality(candidate)
            if q<score+.055:continue
            t=s.measure(c.ids,candidate[idx],c.extra,locked=True)
            if not t.fail and t.fill>=c.fill*.91:
                best,score=t,q
        # Many curved caps have a parallel fan whose bounding box is tilted.
        # Pick its dominant line family before snapping small residual deviations.
        if score<.38:
            candidates=[]
            for i in length.argsort()[-8:]:
                rot=z*np.exp(-1j*np.arctan2(v[i,1],v[i,0]))
                pts=np.column_stack((rot.real,rot.imag))
                d=abs(pts[a]-pts[b]).min(1)
                strength=length[d<.045*length].sum()/length.sum()
                if strength>score+.18 and np.prod(np.ptp(pts,axis=0))<=1.26*np.prod(np.ptp(uv,axis=0)):
                    candidates.append((strength,pts))
            if candidates:
                uv=max(candidates,key=lambda pair:pair[0])[1]
    s.local[c.ci]=np.arange(len(idx))
    tri=idx[s.local[s.tri[[k for i in c.ids for k in s.tidx[i]]]]]
    def diffs(y):
        t=y[tri]
        return t[:,1:]-t[:,:1]
    base=diffs(uv)
    area=np.linalg.det(base)
    if (area<=0).any():return c
    inv=np.linalg.inv(base)
    for angle,minimum in [(6,0),(5,0),(8,.32),(3,.2),(1,0)]:
        allowed=np.ones(len(edges),bool)
        for _ in range(10):
            x=align(uv,edges[allowed],angle,minimum)
            jac=inv@diffs(x)
            ratio=np.linalg.det(jac)
            bad=(ratio<.54)|(ratio>1.8)|((jac*jac).sum((1,2))>2.25*ratio)
            if not bad.any():break
            release=np.zeros(len(x),bool)
            release[tri[bad]]=True
            local=allowed&(release[a]|release[b])
            if not local.any():break
            allowed[local]=False
        q=quality(x)
        if q<score+.0001:continue
        z=s.measure(c.ids,x[idx],c.extra,locked=True)
        if debug:print(len(c.ids),angle,minimum,q,z.fail,z.stretch,z.strain)
        if z.fail or z.stretch>c.stretch+.018 or z.strain>c.strain+.11:continue
        best,score=z,q
        break
    return best
