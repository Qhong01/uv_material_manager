"""Unbend existing UV strips without cutting or welding any corners."""
import numpy as np
from .grid import grid

def rails(uv,edges):
    # Find both long contours by intersecting the UV boundary with cross sections.
    a,b=edges.T
    x=np.linspace(.025,.975,64)
    u=uv[a,1,None]
    v=uv[b,1,None]
    hit=(np.minimum(u,v)<=x)&(np.maximum(u,v)>x)
    if not np.all(hit.sum(0)==2):return
    y=uv[a,0,None]+(x-u)*(uv[b,0,None]-uv[a,0,None])/np.where(hit,v-u,1)
    lo=np.where(hit,y,np.inf).argmin(0)
    hi=np.where(hit,y,-np.inf).argmax(0)
    width=y[hi,np.arange(len(x))]-y[lo,np.arange(len(x))]
    if width.max()>.24 or width.min()<.18*width.mean():return
    result=[]
    for index in (lo,hi):
        es=edges[np.unique(index)]
        delta=abs(uv[es[:,1]]-uv[es[:,0]])
        keep=delta[:,1]>delta[:,0]
        if delta[keep,1].sum()<.8:continue
        ids=np.unique(es[keep])
        if np.ptp(uv[ids,0])<.0001:continue
        result.append(ids)
    return result

def flatten(s,c,preserve=False):
    if c.fail or not 12<=len(c.ids)<=600 or c.fill>.94:return c
    size=c.uv.max(0)
    if size[1]<size[0]*2.6 or c.fill*size[0]>.16*size[1]:return c
    uv,inv=np.unique(c.uv/size[1],axis=0,return_inverse=True)
    inv=inv.ravel()
    nxt=np.arange(1,len(inv)+1)
    ends=np.cumsum([len(s.faces[i]) for i in c.ids])
    nxt[ends-1]=np.r_[0,ends[:-1]]
    edges,count=np.unique(np.sort(np.c_[inv,inv[nxt]],axis=1),axis=0,return_counts=True)
    sides=rails(uv,edges[count==1])
    if not sides:return c
    # For a regular quad strip use grid topology for the two constraints only.
    # Endpoints remain free to slide along the rails, avoiding shear at the slit.
    g=grid(s,c)
    if g and not g.fail and g.fill>.999:
        x=g.uv[:,0]/g.uv[:,0].max()
        pair=[np.unique(inv[abs(x-i)<1e-6]) for i in (0,1)]
        if all(np.ptp(uv[p,1])>.88 for p in pair):sides=pair
    s.local[c.ci]=np.arange(len(inv))
    ids=[k for i in c.ids for k in s.tidx[i]]
    tri=inv[s.local[s.tri[ids]]]
    basis=uv[tri[:,1:]]-uv[tri[:,:1]]
    det=np.linalg.det(basis)
    if det.min()<1e-13:return c
    # Recover an isometric 2D rest frame per 3D triangle, in UV units.
    rest=np.zeros_like(basis)
    rest[:,0,0]=s.L[ids]
    rest[:,1,0]=s.P[ids]
    rest[:,1,1]=s.area[ids]/s.L[ids]
    rest/=size[1]
    if np.min(np.linalg.det(rest))<1e-13:return c
    # Local gradients and cotangent energy in the local rest planes.
    if preserve:rest=basis
    grad=np.linalg.inv(rest)@np.array([[-1.,1,0],[-1.,0,1]])
    original=grad@uv[tri]
    det=np.linalg.det(rest)
    m=len(uv)
    lap=np.zeros((m,m))
    np.add.at(lap,(tri[:,:,None],tri[:,None,:]),grad.transpose(0,2,1)@grad*det[:,None,None])
    try:
        base=np.linalg.inv(lap[1:,1:])
    except np.linalg.LinAlgError:
        return c
    best=c
    score=c.fill-.7*c.strain-.24*c.stretch
    choices=[[p] for p in sides]
    if len(sides)==2:choices.insert(0,sides)
    for pins in choices:
        labels=np.arange(m)
        for p in pins:labels[p]=p[0]
        _,labels=np.unique(labels,return_inverse=True)
        labels=labels.ravel()
        reduced=np.zeros((labels.max()+1,)*2)
        np.add.at(reduced,(labels[:,None],labels[None,:]),lap)
        try:
            back=np.linalg.inv(reduced[1:,1:])
        except np.linalg.LinAlgError:
            continue
        pos=uv.copy()
        for step in range(14):
            jac=grad@pos[tri]
            rot=np.c_[jac[:,0,0]+jac[:,1,1],jac[:,0,1]-jac[:,1,0]]
            rot/=np.maximum(np.linalg.norm(rot,axis=1,keepdims=True),1e-12)
            target=np.stack((rot,np.c_[-rot[:,1],rot[:,0]]),axis=1)
            forces=grad.transpose(0,2,1)@target*det[:,None,None]
            rhs=np.zeros_like(pos)
            np.add.at(rhs,tri,forces)
            pos[:,0]=np.r_[0,back@np.bincount(labels,rhs[:,0])[1:]][labels]
            pos[:,1]=np.r_[0,base@rhs[1:,1]]
        jac=np.linalg.solve(original,grad@pos[tri])
        area=np.linalg.det(jac)
        if not np.isfinite(pos).all() or area.min()<.35 or area.max()>2.2 or np.any((jac*jac).sum((1,2))>3*area):continue
        t=s.measure(c.ids,pos[inv],c.extra,locked=True)
        if t.fail or t.fill<c.fill+.05:continue
        value=t.fill-.7*t.strain-.24*t.stretch
        if value>score and t.strain<c.strain+.14 and t.stretch<c.stretch+.10:
            best,score=t,value
    if not preserve and g and not g.fail and g.fill>.999 and best.fill<.97:
        alt=flatten(s,c,True)
        if alt.fill-.7*alt.strain-.24*alt.stretch>score:return alt
    return best
