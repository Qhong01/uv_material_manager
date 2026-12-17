"""Topology driven cuts for closed box beams and very long regular sleeves."""
from collections import defaultdict,Counter
from types import SimpleNamespace
from .charts import groups
from .grid import grid
import numpy as np

def unbend(s,t,rail,neighbors,turns):
    # Follow cross sections through the two longitudinal rails. Carry the short
    # end caps rigidly with the first and last section to preserve their shape.
    pts={v:xy for i,face in enumerate(t.ids) for v,xy in zip(s.faces[face],t.uv[4*i:4*i+4])}
    ends=Counter(v for edge in rail for v in edge)
    if not set(ends)<=pts.keys():return
    v=min(v for v,n in ends.items() if n==1)
    rows=[]
    prev=None
    for _ in range(len(rail)+1):
        nxt=next((sum(e)-v for e in rail if v in e and sum(e)-v!=prev),None)
        if prev is None or nxt is None:
            prev,v=v,nxt
            continue
        cross=neighbors[v] & turns[nxt,v] & pts.keys()
        if len(cross)!=2:return
        row=[v]
        for w in cross:
            a=v
            side=[]
            while w in pts:
                side.append(w)
                nb=neighbors[w]-turns[a,w]-{a}
                if len(nb)!=1 or len(side)>len(pts):return
                a,w=w,next(iter(nb))
            if len(row)==1:row=side[::-1]+row
            else:row+=side
        if rows and row[0] not in neighbors[rows[-1][0]]:row.reverse()
        rows.append(row)
        prev,v=v,nxt
    if len(set(map(len,rows)))!=1:
        return
    xy=np.array([[pts[v] for v in row] for row in rows])
    center=xy.mean(1)
    u=xy[:,-1]-xy[:,0]
    u/=np.maximum(np.linalg.norm(u,axis=1,keepdims=True),1e-12)
    along=np.c_[-u[:,1],u[:,0]]
    arc=np.linalg.norm(np.diff(center,axis=0),axis=1).cumsum()
    if np.sum(along[:-1]*np.diff(center,axis=0))<0:
        arc=-arc
    height=np.r_[0,arc]
    coords={}
    for k,row in enumerate(rows):
        for v in row:coords[v]=((pts[v]-center[k])@u[k],height[k]+((pts[v]-center[k])@along[k] if k in (0,len(rows)-1) else 0))
    for k in (0,-1):
        queue=list(rows[k])
        for a in queue:
            for v in neighbors[a] & pts.keys()-coords.keys():
                delta=pts[v]-center[k]
                coords[v]=(delta@u[k],height[k]+delta@along[k])
                queue.append(v)
    if len(coords)!=len(pts):return
    uv=np.array([coords[v] for i in t.ids for v in s.faces[i]])
    base=s.measure(t.ids,uv,set(),locked=True)
    # Test uniform width, keeping the two cap transitions undisturbed.
    widths=np.mean(np.sum((xy-center[:,None])*u[:,None],axis=2),axis=0)
    for k,row in enumerate(rows[1:-1],1):
        for v,w in zip(row,widths):coords[v]=(w,height[k])
    flat=s.measure(t.ids,np.array([coords[v] for i in t.ids for v in s.faces[i]]),set(),locked=True)
    if not flat.fail and (base.fail or flat.strain+.3*flat.stretch-flat.fill<base.strain+.3*base.stretch-base.fill):return flat
    return base

def beams(s,c):
    if len(c.ids)<20 or any(len(s.faces[i])!=4 for i in c.ids):return
    pool=set(c.ids)
    if not all(len(s.link[i])==4 and set(s.link[i])<=pool for i in pool):return
    neighbors=defaultdict(set)
    turns=defaultdict(set)
    for i in pool:
        f=s.faces[i]
        for k,v in enumerate(f):
            a,b=f[k-1],f[(k+1)%4]
            neighbors[v].update((a,b))
            turns[a,v].add(b)
            turns[b,v].add(a)
    poles=[v for v in neighbors if len(neighbors[v])!=4]
    if len(poles)!=8 or any(len(neighbors[v])!=3 for v in poles):return
    paths=defaultdict(dict)
    for start in sorted(poles):
        for v in sorted(neighbors[start]):
            a=start
            path=set()
            while True:
                e=tuple(sorted((a,v)))
                if e in path:return
                path.add(e)
                if v in poles:break
                nb=neighbors[v]-turns[a,v]-{a}
                if len(nb)!=1:return
                a,v=v,next(iter(nb))
            paths[start][v]=path
    if len(pool)>40:
        # A single belt through opposite end caps avoids four longitudinal cuts.
        start=min(poles)
        belts=[]
        for path in paths[start].values():
            if len(path)%2 or len(path)>8 or max(map(len,paths[start].values()))<6:continue
            prev,v=None,start
            for _ in range(len(path)//2):
                prev,v=v,next(sum(e)-v for e in path if v in e and sum(e)-v!=prev)
            a=next(w for w in neighbors[v] if tuple(sorted((v,w))) not in path)
            first=v
            cuts=set()
            while True:
                cuts.add(tuple(sorted((v,a))))
                if a==first:break
                nb=neighbors[a]-turns[v,a]-{v}
                if len(nb)!=1 or len(cuts)>len(pool):return
                v,a=a,next(iter(nb))
            links={i:[j for j,e in s.link[i].items() if e not in cuts] for i in pool}
            parts=list(groups(pool,links))
            if len(parts)!=2 or len(parts[0])!=len(parts[1]):continue
            from .charts import solve
            trial=list(solve(s,[(p,set()) for p in parts]))
            if any(t.fail for t in trial):continue
            straight=[]
            for t in trial:
                if t.fill>.85:
                    straight.append(t)
                    continue
                verts={w for i in t.ids for w in s.faces[i]}
                rail=max((p for a in paths for p in paths[a].values() if all(v in verts for e in p for v in e)),key=len,default=())
                z=unbend(s,t,rail,neighbors,turns) if rail else None
                if z and not z.fail and z.fill>.8:straight.append(z)
            if len(straight)==2 and max(z.strain for z in straight)<.45:
                belts.append(straight)
        if belts:
            return min(belts,key=lambda ts:sum(t.strain+1-t.fill for t in ts))
    def cycles(seq):
        if len(seq)==8:
            if seq[0] in paths[seq[-1]] and seq[1]<seq[-1]:yield seq
            return
        for v in paths[seq[-1]]:
            if v not in seq:yield from cycles(seq+[v])
    best=None
    penalty=float('inf')
    for seq in cycles([min(poles)]):
        cuts=set().union(*(paths[v][seq[k-1]] for k,v in enumerate(seq)))
        links={i:[j for j,e in s.link[i].items() if e not in cuts] for i in pool}
        parts=list(groups(pool,links))
        if len(parts)!=2:continue
        trial=[grid(s,SimpleNamespace(ids=ids,extra=set())) for ids in parts]
        if any(not t or t.fail or t.strain>1.1 for t in trial):continue
        score=sum((t.strain+.5*t.stretch+1.5*(1-t.fill))*t.area/c.area for t in trial)
        if score<penalty:
            best,penalty=trial,score
    return best

def long_strip(s,c):
    if len(c.ids)<128 or any(len(s.faces[i])!=4 for i in c.ids):return
    pool=set(c.ids)
    rim=defaultdict(list)
    for i in c.ids:
        for e in s.link[i].values():
            if e in c.extra: return
        f=s.faces[i]
        for k,v in enumerate(f):
            e=tuple(sorted((v,f[k-1])))
            if e in s.hard or len(s.edges[e])==1:
                rim[e[0]].append(e[1])
                rim[e[1]].append(e[0])
    if not rim or any(len(r)!=2 for r in rim.values()):return
    ring=[min(rim)]
    for a in ring:
        for b in rim[a]:
            if b not in ring:ring.append(b)
    if 2*len(ring)!=len(rim) or len(ring)>24:return
    wave={i for v in ring for w in rim[v] for i in s.edges[tuple(sorted((v,w)))] if i in pool}
    layers=[]
    left=pool.copy()
    while wave:
        if len(wave)!=len(ring):return
        layers.append(wave)
        left-=wave
        wave={j for i in wave for j in s.link[i] if j in left}
    if left or len(layers)<80:return
    count=max(2,round(len(layers)/(7*len(ring))))
    out=[]
    for block in np.array_split(np.arange(len(layers)),count):
        ids=tuple(sorted(set.union(*(layers[i] for i in block))))
        cut=set()
        a=min(ring)
        for k in block:
            candidates=[e for i in layers[k] for j,e in s.link[i].items() if a in e and j in layers[k]]
            if not candidates:return
            e=min(candidates)
            cut.add(e)
            a=sum(e)-a
            ring=list({v for i in layers[k] for v in s.faces[i]}-set(ring))
        t=grid(s,SimpleNamespace(ids=ids,extra=cut))
        if not t or t.fail or t.strain>.45:return
        out.append(t)
    return out

def capped(s,c):
    """Follow transverse rings from an open end, stop at the terminal cap."""
    from .charts import boundary,bridge
    from collections import Counter
    if len(c.ids)<24:return
    count=Counter(e for i in c.ids for e in boundary(s.faces[i]))
    rim={e for e,n in count.items() if n==1}
    corners=Counter(v for e in rim for v in e)
    if not (4<=len(rim)<=32) or any(n!=2 for n in corners.values()):return
    if len(list(groups(c.ids,s.link)))!=1:return
    left=set(c.ids)
    layers=[]
    while left:
        wave={i for e in rim for i in s.edges[e] if i in left}
        if len(wave)!=len(rim) or any(len(s.faces[i])!=4 for i in wave):break
        fringe=Counter(e for i in wave for e in boundary(s.faces[i]))
        nxt={e for e,n in fringe.items() if n==1 and e not in rim}
        if len(nxt)!=len(rim):break
        if {v for e in nxt for v in e}&{v for e in rim for v in e}:break
        layers.append(wave)
        left-=wave
        rim=nxt
    if not left or len(left)>len(rim) or len(layers)<3:return
    sides=tuple(sorted(set(c.ids)-left))
    path=bridge([s.faces[i] for i in sides],s.xyz)
    if not path:return
    t=grid(s,SimpleNamespace(ids=sides,extra=path))
    cap=grid(s,SimpleNamespace(ids=tuple(sorted(left)),extra=set()))
    if not cap and t and all(len(s.faces[i])==3 for i in left):
        # A radial triangle fan is a cap, not part of the tube wall.
        axis=set.intersection(*(set(s.faces[i]) for i in left))
        if len(axis)!=1:return
        ids=tuple(sorted(left))
        points=s.xyz[[v for i in ids for v in s.faces[i]]]
        points=points-points.mean(0)
        uv=points@np.linalg.eigh(points.T@points)[1][:,1:]
        if np.linalg.det(uv[1:3]-uv[0])<0:uv[:,1]*=-1
        cap=s.measure(ids,uv,set())
    if not cap or not t or cap.fail or t.fail or t.strain>.47:return
    return [t,cap]

def toroidal(s,c):
    """Try a tubular ring coordinate frame, allowing holes and triangulated junctions."""
    if len(c.ids)<70 or (not c.fail and c.fill>.62):return
    vertices=np.array([v for i in c.ids for v in s.faces[i]])
    vs,indices=np.unique(vertices,return_inverse=True)
    points=s.xyz[vs]
    z,x,y=((points-points.mean(0))@np.linalg.eigh(np.cov(points.T))[1]).T
    u,v,t=np.linalg.lstsq(np.c_[2*x,2*y,np.ones(len(x))],x*x+y*y,rcond=None)[0]
    x=x-u
    y=y-v
    r=np.hypot(x,y)
    radius=(r.max()+r.min())/2
    if radius<1e-10 or np.ptp(r)>.38*radius or np.ptp(z)<.01*radius:return
    z=z-(z.min()+z.max())/2
    a=r-radius
    minor=np.hypot(a,z)
    if minor.min()<minor.max()*.55:return
    major=np.arctan2(y,x)
    if np.ptp(np.unwrap(np.sort(major)))<5.8:return
    angles=np.column_stack((major,np.arctan2(z,a)))
    idx=indices.ravel()
    scale=np.array([radius,np.median(minor)])
    ends=np.cumsum([len(s.faces[i]) for i in c.ids])
    first=np.repeat(np.r_[0,ends[:-1]],np.diff(np.r_[0,ends]))
    period=2*np.pi
    delta=np.round((angles[idx[first]]-angles[idx])/period)*period
    raw=angles[idx]+delta
    center=np.add.reduceat(raw,np.r_[0,ends[:-1]],axis=0)/np.diff(np.r_[0,ends])[:,None]
    for shift in ((0,0),(1.3,1.5),(2.6,.8)):
        tile=np.floor((center+shift)/period)
        uv=(raw-period*tile[np.searchsorted(ends,np.arange(len(idx)),side='right')])*scale
        if np.linalg.det(uv[1:3]-uv[0])<0:uv[:,1]*=-1
        uv=np.round(uv/radius,11)*radius
        g=s.measure(c.ids,uv,set(),locked=True)
        if not g.fail and g.fill>.84 and g.strain<.35:return g

def paired_cap(s,c):
    """Virtually recover split quads for capped strips. Never change the source mesh."""
    from .charts import Surface
    from collections import Counter
    from types import SimpleNamespace
    from .charts import boundary
    if not 15<len(c.ids)<600:return
    triangles={i for i in c.ids if len(s.faces[i])==3}
    if not triangles or len(triangles)%2 or len(triangles)>100:return
    count=Counter(e for i in c.ids for e in boundary(s.faces[i]))
    rim={v for e,n in count.items() if n==1 for v in e}
    if not 4<=len(rim)<=32:return
    val=Counter(v for e in count for v in e)
    pair={}
    while triangles:
        def candidates(i):
            return [j for j,e in s.link[i].items() if j in triangles and all(val[v]>(3 if v in rim else 4) for v in e)]
        i=min(sorted(triangles),key=lambda i:len(candidates(i)))
        if not candidates(i):return
        j=max(candidates(i),key=lambda j:s.length[s.link[i][j]])
        for v in s.link[i][j]:val[v]-=1
        pair[i]=j
        pair[j]=i
        triangles.difference_update((i,j))
    polys=[]
    origin=[]
    for i in c.ids:
        if i not in pair:
            origin.append([i])
            polys.append(s.faces[i])
        elif i<pair[i]:
            j=pair[i]
            e=s.link[i][j]
            a=s.faces[i]
            k=next(k for k,v in enumerate(a) if v not in e)
            d=next(v for v in s.faces[j] if v not in e)
            polys.append((a[k],a[(k+1)%3],d,a[k-1]))
            origin.append([i,j])
    temp=Surface(s.xyz,polys,s.hard)
    def transfer(ids,uv,extra):
        corners={}
        for k,i in enumerate(ids):
            for j in origin[i]:
                corners[j]=[uv[4*k+polys[i].index(v)] for v in s.faces[j]]
        ids=tuple(sorted(corners))
        return s.measure(ids,np.concatenate([corners[i] for i in ids]),extra)
    temp.measure=transfer
    return capped(temp,SimpleNamespace(ids=tuple(range(len(polys)))))
