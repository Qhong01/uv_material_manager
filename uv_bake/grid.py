"""Unfold a regular quad sheet into integer cells, then restore row/column lengths."""
from collections import defaultdict
import numpy as np

def grid(s,c):
    ids=set(c.ids)
    if any(len(s.faces[i])!=4 for i in ids):return
    first=c.ids[0]
    extra=set(c.extra)
    if all(len(s.link[i])==4 and set(s.link[i])<=ids for i in ids):
        # Closed quad torus: trace two intersecting straight edge loops.
        neighbors=defaultdict(set)
        corners=defaultdict(set)
        for i in ids:
            f=s.faces[i]
            for k,v in enumerate(f):
                a,b=f[k-1],f[(k+1)%4]
                neighbors[v].update((a,b))
                corners[(a,v)].add(b)
                corners[(b,v)].add(a)
        start=s.faces[first][0]
        for v in (s.faces[first][1],s.faces[first][-1]):
            a=start
            for _ in range(len(ids)+1):
                extra.add(tuple(sorted((a,v))))
                if v==start:break
                straight=neighbors[v]-corners[a,v]-{a}
                if len(straight)!=1:return
                a,v=v,next(iter(straight))
            else:return
    q=[first]
    cells={q[0]:[(0,0),(1,0),(1,1),(0,1)]}
    used=set()
    lengths=[defaultdict(list),defaultdict(list)]
    for i in q:
        f=s.faces[i]
        co=cells[i]
        center=tuple(map(sum,zip(*co)))
        if center in used:return
        used.add(center)
        for k,a in enumerate(f):
            b=f[(k+1)%4]
            e=min(a,b),max(a,b)
            x,y=co[k]
            X,Y=co[(k+1)%4]
            if x!=X:lengths[0][min(x,X)].append(s.length[e])
            else:lengths[1][min(y,Y)].append(s.length[e])
            if e in s.hard or e in extra:continue
            for j in s.edges[e]:
                if j==i or j not in ids:continue
                h=s.faces[j].index(b)
                if s.faces[j][(h+1)%4]!=a:return
                dx,dy=Y-y,x-X
                other=[(X,Y),(x,y),(x+dx,y+dy),(X+dx,Y+dy)]
                other=other[-h:]+other[:-h]
                if j in cells:
                    if cells[j]!=other:return
                else:
                    cells[j]=other
                    q.append(j)
    if len(q)!=len(ids):return
    lut=[]
    for d in lengths:
        pos={min(d):0}
        for k in sorted(d):pos[k+1]=pos[k]+sum(d[k])/len(d[k])
        lut.append(pos)
    uv=np.array([(lut[0][x],lut[1][y]) for i in c.ids for x,y in cells[i]])
    return s.measure(c.ids,uv,extra)

def rectangle(s,c):
    """Fit single-boundary panels to a rectangle; retain UV only after distortion tests."""
    if c.fail or c.extra or c.fill<.57 or c.fill>.995:return
    edges={}
    indices=defaultdict(list)
    pos=0
    for i in c.ids:
        f=s.faces[i]
        for k,v in enumerate(f):
            indices[v].append(pos)
            pos+=1
            w=f[(k+1)%len(f)]
            if (w,v) in edges:del edges[w,v]
            else:edges[v,w]=True
    nxt=dict(edges)
    if len(nxt)!=len(edges) or len(nxt)<4:return
    loop=[next(iter(nxt))]
    for _ in range(len(nxt)-1):
        v=nxt.get(loop[-1])
        if v is None or v==loop[0]:return
        loop.append(v)
    if nxt.get(loop[-1])!=loop[0]:return
    corners=np.array([[0,0],[1,0],[1,1],[0,1]])
    size=c.uv.max(0)
    normalized=c.uv[[indices[i][0] for i in loop]]/size
    pins=[int(np.sum((normalized-x)**2,axis=1).argmin()) for x in corners]
    if len(set(pins))<4:return
    uv=c.uv.copy()
    n=len(loop)
    if sum((pins[(i+1)%4]-pins[i])%n for i in range(4))!=n:return
    for k,a in enumerate(pins):
        b=pins[(k+1)%4]
        path=[loop[t%n] for t in range(a,b+1 if b>a else b+n+1)]
        d=np.array([0]+[s.length[tuple(sorted(e))] for e in zip(path,path[1:])]).cumsum()
        if d[-1]<1e-12:return
        for v,u in zip(path,d/d[-1]):
            uv[indices[v]]=(corners[k]*(1-u)+corners[(k+1)%4]*u)*size
    return s.measure(c.ids,uv,set())

