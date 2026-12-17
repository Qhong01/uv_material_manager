"""For two rails meeting at both ends, slit each rail once on the inner side."""
from collections import defaultdict
from .charts import groups,solve


def simplify(s,parts):
    ids=tuple(sorted(i for p in parts for i in p.ids))
    owner={i:k for k,p in enumerate(parts) for i in p.ids}
    graph=defaultdict(set)
    for i in ids:
        for j,(v,w) in s.link[i].items():
            if j in owner and owner[i]!=owner[j]:
                graph[v].add(w)
                graph[w].add(v)
    ends=[v for v in graph if len(graph[v])!=2]
    if len(ends)!=2 or any(len(graph[v])!=4 for v in ends):return
    chains=[]
    a,b=ends
    for v in graph[a]:
        seq=[a,v]
        while seq[-1] not in ends:
            seq.append(sum(graph[seq[-1]])-seq[-2])
        if seq[-1]!=b:return
        chains.append(seq)
    chains.sort(key=len)
    if len(chains[2])<len(chains[1])+6:return
    x,y=chains[2:]
    jobs=[]
    opts=[]
    links=[]
    for start,end in ((x,y),(x[::-1],y[::-1])):
        nearby=[(i,j) for i,w in enumerate(start[2:len(start)//3],2) for j,z in enumerate(end[2:len(end)//3],2) if tuple(sorted((w,z))) in s.edges]
        if not nearby:break
        links.append(min(nearby,key=sum))
    if len(links)!=2:return
    for clean in (False,True):
        cut=set()
        for seq in (x,y):
            path=[]
            for w in seq:
                if clean:
                    while len(path)>1 and tuple(sorted((path[-2],w))) in s.edges:path.pop()
                path.append(w)
            cut.update(tuple(sorted(e)) for e in zip(path,path[1:]))
        for (i,j),p,q in zip(links,(x,x[::-1]),(y,y[::-1])):
            cut.add(tuple(sorted((p[i],q[j]))))
        split=list(groups(ids,{i:[j for j,e in s.link[i].items() if e not in cut] for i in ids}))
        if len(split)!=2:continue
        jobs.extend((p,cut) for p in split)
        opts.append(cut)
    if not jobs:return
    results=solve(s,jobs)
    best=None
    quality=float('inf')
    for cut in opts:
        ts=[next(results),next(results)]
        if all(not t.fail and t.stretch<.07 and t.fill>.7 for t in ts):
            for t in ts:
                pool=set(t.ids)
                t.extra={e for e in cut if set(s.edges[e])<=pool}
            score=sum(t.strain-t.fill for t in ts)+.01*len(cut)
            if score<quality:best,quality=ts,score
    return best
