"""Pair local X mirror charts by reversed face winding, with unique corner matches."""
from mathutils.kdtree import KDTree
import numpy as np

def pairs(s,charts):
    vs=sorted({v for c in charts for i in c.ids for v in s.faces[i]})
    xyz=s.xyz[vs]
    if not len(vs) or xyz[:,0].min()>=-1e-6 or xyz[:,0].max()<=1e-6:return {}
    tree=KDTree(len(vs))
    for v in vs:tree.insert(s.xyz[v],v)
    tree.balance()
    flip={}
    for v in vs:
        hit=tree.find_range(s.xyz[v]*[-1,1,1],1e-5)
        if len(hit)==1:flip[v]=hit[0][1]
    index={frozenset(s.faces[i]):(k,i) for k,c in enumerate(charts) for i in c.ids}
    matched={}
    for k,c in enumerate(charts):
        if any(v not in flip or s.xyz[v,0]>1e-6 for i in c.ids for v in s.faces[i]):continue
        corners=[]
        master=None
        used=set()
        for i in c.ids:
            verts=[flip[v] for v in s.faces[i]]
            pair=index.get(frozenset(verts))
            if pair is None:break
            a,j=pair
            if a==k or j in used or (master is not None and a!=master) or len(charts[a].ids)!=len(c.ids):break
            start=s.faces[j].index(verts[0])
            if any(v!=s.faces[j][start-h] for h,v in enumerate(verts)):break
            if any(tuple(sorted((v,verts[h-1]))) in s.hard and abs(s.xyz[v,0])+abs(s.xyz[verts[h-1],0])<1e-6 for h,v in enumerate(verts)):break
            master=a
            used.add(j)
            corners.extend(s.corners[j][start-h] for h in range(len(verts)))
        else:
            # Require identical seam layout, including cuts inside a chart.
            if master is None or charts[master].extra or c.extra:continue
            matched[k]=corners
    return matched
