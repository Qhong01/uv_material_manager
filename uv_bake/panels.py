"""Classify continuous local-space panels before the generic partition search."""
from collections import Counter,defaultdict
from types import SimpleNamespace
import numpy as np
from .charts import groups,boundary,solve
from .grid import grid

def wheel(s,c):
    if len(c.ids)<96 or any(len(s.faces[i])!=4 for i in c.ids):return
    edges=Counter(e for i in c.ids for e in boundary(s.faces[i]))
    adj=defaultdict(set)
    rim=defaultdict(set)
    for (a,b),count in edges.items():
        adj[a].add(b)
        adj[b].add(a)
        if count==1:
            rim[a].add(b)
            rim[b].add(a)
    ends=list(groups(rim,rim))
    if len(ends)!=2 or len(ends[0])!=len(ends[1]) or len(ends[0])<12:return
    rings=[set(ends[0])]
    seen=set(rings[0])
    while len(seen)<len(adj):
        nxt=set.union(*(adj[v] for v in rings[-1]))-seen
        if len(nxt)!=len(ends[0]):return
        seen.update(nxt)
        rings.append(nxt)
    if len(rings)<7 or rings[-1]!=set(ends[1]):return
    pts=np.array([s.xyz[sorted(r)] for r in rings])
    center=pts.mean(1)
    radius=np.linalg.norm(pts-center[:,None],axis=2)
    r=radius.mean(1)
    if radius.std(1).max()>.005*r.max() or max(r[0],r[-1])>.8*r.max():return
    # The tread ends where the radial change exceeds the axial advance.
    dx=np.linalg.norm(np.diff(center,axis=0),axis=1)
    tread=abs(np.diff(r))<dx
    lo=hi=int(r.argmax())
    while lo and tread[lo-1]:lo-=1
    while hi<len(tread) and tread[hi]:hi+=1
    if lo<2 or hi>len(rings)-3 or hi-lo<2:return
    row={v:i for i,ring in enumerate(rings) for v in ring}
    parts=[[],[],[]]
    for i in c.ids:
        k=min(row[v] for v in s.faces[i])
        parts[int(k>=lo)+int(k>=hi)].append(i)
    v=min(rings[lo],key=lambda v:(s.xyz[v,2],v))
    cut=set()
    for ring in rings[lo+1:hi+1]:
        nxt=adj[v]&ring
        if len(nxt)!=1:return
        w=nxt.pop()
        cut.add(tuple(sorted((v,w))))
        v=w
    band=grid(s,SimpleNamespace(ids=tuple(parts[1]),extra=cut))
    if not band or band.fail or band.strain>.25:return
    sides=list(solve(s,[(tuple(p),set()) for p in parts[::2]]))
    if not any(t.fail for t in sides):return sides+[band]

def shell(s,c):
    if len(c.ids)<180:return
    n=s.normals[list(c.ids)]
    if any(np.sum(n[:,a]*sign>.99)<10 for a in (0,1) for sign in (1,-1)):return
    # Keep the side flats together and put the fillets on the end panels.
    for limit in (.995,.98,.9,.72):
        tags={i:(1 if x>0 else -1) if abs(x)>limit else (2 if y>0 else -2) for i,(x,y,z) in zip(c.ids,n)}
        parts=list(groups(c.ids,{i:[j for j in s.link[i] if tags.get(j)==tags[i]] for i in c.ids}))
        if len(parts)!=4 or min(map(len,parts))<20:continue
        jobs=[]
        for p in parts:
            verts={v for i in p for v in s.faces[i]}
            mid=sum([min(s.xyz[v,0] for v in verts),max(s.xyz[v,0] for v in verts)])/2
            if abs(tags[p[0]])==2 and all(min(s.xyz[v,0] for v in s.faces[i])>=mid-1e-6 or max(s.xyz[v,0] for v in s.faces[i])<=mid+1e-6 for i in p):
                halves=[tuple(i for i in p if (s.centers[i,0]>mid)==side) for side in (True,False)]
                if len(halves[0])==len(halves[1]) and all(len(list(groups(h,s.link)))==1 for h in halves):
                    jobs.extend(halves)
                    continue
            jobs.append(p)
        trial=list(solve(s,[(p,set()) for p in jobs]))
        if all(not t.fail and t.strain<.5 for t in trial):return trial

def relief(s,c):
    """Open long creases or release a rounded box at its rim corners."""
    if len(c.ids)<50 or (not c.fail and c.strain<.09 and c.stretch<.06):return
    incidence=Counter(e for i in c.ids for e in boundary(s.faces[i]))
    if any(e in s.hard and count==2 for e,count in incidence.items()):return
    rim=defaultdict(set)
    adj=defaultdict(set)
    crease=defaultdict(set)
    for (v,w),n in incidence.items():
        adj[v].add(w)
        adj[w].add(v)
        if n==1:
            rim[v].add(w)
            rim[w].add(v)
        elif n==2:
            a,b=s.edges[v,w]
            if s.normals[a]@s.normals[b]<.945:
                crease[v].add(w)
                crease[w].add(v)
    if not rim or len(list(groups(rim,rim)))==2:return
    paths=[]
    for chain in groups(crease,crease):
        if len(chain)<12 or any(len(crease[v])>2 for v in chain):continue
        ends=[v for v in chain if len(crease[v])==1]
        if len(ends)==2 and all(v in rim for v in ends):
            paths.append({(v,w) for v in chain for w in crease[v] if v<w})
    if len(list(groups(rim,rim)))==1 and all(len(r)==2 for r in rim.values()):
        corners=[]
        for v,(a,b) in rim.items():
            x,y=s.xyz[[a,b]]-s.xyz[v]
            if x@y>-.55*np.linalg.norm(x)*np.linalg.norm(y):corners.append(v)
        if 3<=len(corners)<=6:
            path=set()
            for v in corners:
                q=adj[v]-rim.keys()
                if not q:break
                w=max(q,key=lambda u:np.linalg.norm(s.xyz[u]-s.xyz[v]))
                a,b=rim[v]
                axis=np.cross(s.xyz[a]-s.xyz[v],s.xyz[b]-s.xyz[v])
                axis/=max(np.linalg.norm(axis),1e-12)
                path.add(tuple(sorted((v,w))))
                for _ in range(5):
                    candidates=[]
                    for u in adj[w]-rim.keys()-{v}:
                        e=tuple(sorted((w,u)))
                        a,b=s.edges[e]
                        if abs((s.xyz[u]-s.xyz[w])@axis)>.7*s.length[e]:
                            candidates.append((s.normals[a]@s.normals[b],u))
                    if not candidates:break
                    value,u=min(candidates)
                    if value>.65:break
                    path.add(tuple(sorted((u,w))))
                    v,w=w,u
            else:
                paths.append(path)
    if not paths:return
    # Remove small end closures only if both ends sit on an existing opening.
    tips={e for e,n in incidence.items() if n==2 and all(v in rim for v in e)}
    if 1<=len(tips)<=16 and len(paths)>=2:
        links={i:[j for j,e in s.link[i].items() if e not in tips] for i in c.ids}
        pieces=list(groups(c.ids,links))
        small={i for p in pieces if len(p)<=4 for i in p}
        tipcuts={e for e in tips if sum(i in small for i in s.edges[e])==1}
        if tipcuts:paths.extend([p|tipcuts for p in paths])
    options=[]
    jobs=[]
    for path in paths:
        parts=list(groups(c.ids,{i:[j for j,e in s.link[i].items() if e not in path] for i in c.ids}))
        if len(parts)>4:continue
        options.append(len(parts))
        jobs.extend((p,path) for p in parts)
    if not jobs:return
    results=solve(s,jobs)
    best=None
    score=100 if c.fail else c.strain+.6*c.stretch-.025
    for count in options:
        trial=[next(results) for _ in range(count)]
        if any(t.fail for t in trial):continue
        cost=sum(t.area*(t.strain+.6*t.stretch) for t in trial)/c.area+.03*(count-1)
        if c.fail and count>1:
            cost+=.6*sum(s.length[e] for e in trial[0].extra)/np.sqrt(c.area)
        if cost<score:
            best,score=trial,cost
    if best and all(t.stretch<.13 and t.fill>.48 for t in best):
        for t in best:
            pool=set(t.ids)
            t.extra={e for e in t.extra if set(s.edges[e])<=pool}
        return best

def collar(s,c):
    """Find a complete shoulder around a perforated cap, then open its skirt."""
    if len(c.ids)<50 or c.fail or c.stretch<.25:return
    incidence=Counter(e for i in c.ids for e in boundary(s.faces[i]))
    rim=defaultdict(set)
    adj=defaultdict(set)
    for (a,b),count in incidence.items():
        adj[a].add(b)
        adj[b].add(a)
        if count==1:
            rim[a].add(b)
            rim[b].add(a)
    rings=sorted(groups(rim,rim),key=len,reverse=True)
    if len(rings)<3 or len(rings[0])<2*len(rings[1]):return
    wave=set(rings[0])
    seen=set(wave)
    parent={}
    jobs=[]
    for _ in range(6):
        nxt={w:v for v in wave for w in adj[v]-seen}
        wave=set(nxt)
        if not wave or wave&rim.keys():break
        parent.update(nxt)
        seen.update(wave)
        if any(len(adj[v]&wave)!=2 for v in wave):continue
        cut={(v,w) for v in wave for w in adj[v]&wave if v<w}
        dots=[s.normals[a]@s.normals[b] for e in cut for a,b in [s.edges[e]]]
        if np.median(dots)>.96:continue
        parts=list(groups(c.ids,{i:[j for j,e in s.link[i].items() if e not in cut] for i in c.ids}))
        if len(parts)!=2:continue
        v=min(wave,key=lambda i:(s.xyz[i,2],i))
        path=set()
        while v in parent:
            path.add(tuple(sorted((v,parent[v]))))
            v=parent[v]
        jobs.extend((p,path if v in {w for i in p for w in s.faces[i]} else set()) for p in parts)
    if not jobs:return
    results=solve(s,jobs)
    best=None
    score=c.stretch+c.strain-.1
    for _ in range(len(jobs)//2):
        ts=[next(results),next(results)]
        if any(t.fail for t in ts):continue
        cost=sum(t.area*(t.stretch+t.strain) for t in ts)/c.area
        if cost<score:score,best=cost,ts
    return best
