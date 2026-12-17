import numpy as np
from mathutils.geometry import box_fit_2d
from mathutils import Vector
from types import SimpleNamespace
from .charts import Surface,boundary,groups

def overlap(t):
    if len(t)<2:return False
    # Broad phase then separating axes. Ignore contacts within chart-scale floating point noise.
    lo=t.min(1)
    hi=t.max(1)
    ix=lo[:,0].argsort()
    stop=lo[ix,0].searchsorted(hi[ix,0])
    counts=np.maximum(0,stop-np.arange(len(t))-1)
    a=np.repeat(np.arange(len(t)),counts)
    b=a+1+np.arange(len(a))-np.repeat(counts.cumsum()-counts,counts)
    a,b=ix[a],ix[b]
    keep=(hi[a,1]>lo[b,1])&(hi[b,1]>lo[a,1])
    x,y=t[a[keep]],t[b[keep]]
    if not len(x):return False
    v=np.concatenate([np.roll(z,1,axis=1)-z for z in (x,y)],axis=1)
    axes=np.stack([-v[:,:,1],v[:,:,0]],axis=1)
    p=x@axes
    q=y@axes
    eps=1e-8*np.linalg.norm(axes,axis=1)
    return bool(np.any(np.all((p.max(1)>q.min(1)+eps)&(q.max(1)>p.min(1)+eps),axis=1)))

class Model(Surface):
    def init_metric(self):
        self.tidx=[]
        tri=[]
        for i in range(len(self.faces)):
            self.tidx.append(range(len(tri),len(tri)+len(self.tris[i])))
            tri.extend(self.tris[i])
        self.tri=np.array(tri)
        v=self.xyz[[v for f in self.faces for v in f]][self.tri]
        x,y=v[:,1]-v[:,0],v[:,2]-v[:,0]
        self.area=np.linalg.norm(np.cross(x,y),axis=1)
        self.L=np.maximum(np.linalg.norm(x,axis=1),1e-15)
        self.P=(x*y).sum(1)/self.L
        self.local=np.empty(self.size,int)
        self.rot=np.exp(1j*np.arange(0,90,2)*np.pi/180)

    def measure(self,ids,uv,extra,locked=False):
        ci=[v for i in ids for v in self.corners[i]]
        self.local[ci]=np.arange(len(ci))
        idx=[k for i in ids for k in self.tidx[i]]
        uv=uv-uv.mean(0)
        uv/=max(abs(uv).max(),1e-15)
        t=uv[self.local[self.tri[idx]]]
        A=self.area[idx]
        L=self.L[idx,None]
        u=(t[:,1]-t[:,0])/L
        w=(t[:,2]-t[:,0]-u*self.P[idx,None])*L/np.maximum(A[:,None],1e-20)
        det=u[:,0]*w[:,1]-u[:,1]*w[:,0]
        sigma=np.linalg.svd(np.stack([u,w],1),compute_uv=False)
        ratio=sigma[:,0]/np.maximum(sigma[:,1],1e-18)
        area=max(A.sum(),1e-18)
        avg=max(A@abs(det)/area,1e-18)
        fail=bool((det<=1e-10*avg).any()) or (not (det<0).all() and overlap(t))
        stretch=A@(ratio>1.15)/area
        strain=A@(np.minimum(abs(np.log(np.maximum(abs(det)/avg,1e-14))),3)+np.minimum(abs(ratio-1),3))/area
        angle=0 if locked else box_fit_2d([Vector(v) for v in uv])
        z=(uv[:,0]+1j*uv[:,1])[:,None]*np.exp(1j*np.array([angle,-angle,0]))
        r=z[:,(np.ptp(z.real,axis=0)*np.ptp(z.imag,axis=0)).argmin()]
        xy=np.column_stack((r.real,r.imag))
        xy=(xy-xy.min(0))/np.sqrt(avg)
        fill=min(1,area/2/max(np.prod(xy.max(0)),1e-18))
        if xy[:,0].max()>xy[:,1].max():
            xy=np.column_stack((xy[:,1],xy[:,0].max()-xy[:,0]))
        return SimpleNamespace(ids=ids,uv=xy,ci=ci,area=area/2,fill=fill,fail=fail,
            extra=extra,stretch=stretch,strain=strain)

