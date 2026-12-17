"""Screen cut candidates cheaply in local UV before running expensive unwrap trials."""
import numpy as np
from .charts import groups

def splits(s,c):
    if c.fail or len(c.ids)<5 or c.fill>.81:return
    bounds=[]
    cursor=0
    for i in c.ids:
        poly=c.uv[cursor:cursor+len(s.faces[i])]
        cursor+=len(poly)
        bounds.append((poly.min(0),poly.max(0)))
    bounds=np.array(bounds)
    center=bounds.mean(1)
    box=c.uv.max(0)
    pool=set(c.ids)
    def area(t):
        return np.prod(t[:,1].max(0)-t[:,0].min(0))
    best=[]
    for axis in range(2):
        for d in np.linspace(.05,.95,19):
            mask=center[:,axis]<box[axis]*d
            if not mask.any() or mask.all():continue

            gain=1-(area(bounds[mask])+area(bounds[~mask]))/np.prod(box)
            if gain<.02:continue
            left={i for i,v in zip(c.ids,mask) if v}
            right=pool-left
            length=sum(s.length[e] for i in left for j,e in s.link[i].items() if j in right)
            parts=tuple(sorted(list(groups(left,s.link))+list(groups(right,s.link))))
            if len(parts)>2:
                # Keep scraps attached to their neighbours, splitting at only one neck.
                big=sorted(parts,key=len,reverse=True)
                for a in big[:2]:
                    rest=tuple(sorted(pool-set(a)))
                    if len(list(groups(rest,s.link)))==1:
                        best.append((gain-.1*length/np.sqrt(c.area),tuple(sorted([a,rest]))))
                continue
            value=gain-.16*(len(parts)-2)-.12*length/np.sqrt(c.area)
            best.append((value,parts))
    if len(c.ids)>12:
        # Thin strips and appendages often have a single cross edge.
        for i in c.ids:
            for j,e in s.link[i].items():
                if i>=j or j not in pool:continue
                q=[i]
                seen={i}
                for u in q:
                    for v in s.link[u]:
                        if v in pool and v not in seen and (u,v)!=(i,j):
                            seen.add(v)
                            q.append(v)
                    if j in seen:break
                if j in seen:continue
                mask=np.array([k in seen for k in c.ids])
                gain=1-(area(bounds[mask])+area(bounds[~mask]))/np.prod(box)
                if gain>.08:
                    best.append((gain-.1*s.length[e]/np.sqrt(c.area),tuple(sorted([tuple(sorted(seen)),tuple(sorted(pool-seen))]))))
    for _,parts in sorted(set(best),reverse=True)[:6 if len(pool)>100 else 2]:yield parts

