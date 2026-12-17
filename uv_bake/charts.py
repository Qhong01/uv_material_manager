"""Geometry-only chart generation for Blender 5.3 background jobs."""
from collections import defaultdict
import math
import numpy as np
import bpy
from .bridge import bridge

def groups(ids, neighbors):
    left=set(ids)
    while left:
        q=[left.pop()]
        for i in q:
            for j in neighbors[i]:
                if j in left:
                    left.remove(j)
                    q.append(j)
        yield tuple(sorted(q))

def boundary(face):
    for a,b in zip(face,face[1:]+face[:1]):
        yield (min(a,b),max(a,b))

class Surface:
    def __init__(self,xyz,faces,hard):
        self.xyz=np.array(xyz)
        self.faces=faces
        self.hard=hard
        self.link=defaultdict(dict)
        self.edges=defaultdict(list)
        self.corners=[]
        start=0
        for i,f in enumerate(faces):
            self.corners.append(list(range(start,start+len(f))))
            start+=len(f)
            for e in boundary(f):
                self.edges[e].append(i)
        self.size=start
        for e,ids in self.edges.items():
            if len(ids)==2 and e not in hard:
                a,b=ids
                self.link[a][b]=self.link[b][a]=e
        self.length={e:math.dist(xyz[e[0]],xyz[e[1]]) for e in self.edges}
        self.initial=list(groups(range(len(faces)),self.link))

    def partition(self,ids,deep=False):
        idx=list(ids)
        n=self.normals[idx]
        x=self.centers[idx]
        axis=np.linalg.eigh(np.cov(x.T))[1][:,-1]
        directions=[(x-x.mean(0))@axis]
        if deep and 8<len(ids)<1500:
            for vector in np.linalg.eigh(np.cov(x.T))[1][:,:2].T:
                directions.extend([(x-x.mean(0))@vector,n@vector])
        a=n[np.argmin(n@n.mean(0))]
        directions.append(n@(a-n[np.argmin(n@a)]))
        seen=set()
        # Geodesic bisection avoids isolating individual faces on corrugated geometry.
        pool=set(ids)
        def grow(a):
            q=[a]
            dist={a:0}
            for i in q:
                for j in self.link[i]:
                    if j in pool and j not in dist:
                        dist[j]=dist[i]+1
                        q.append(j)
            return dist,q[-1]
        _,a0=grow(ids[0])
        dist,b0=grow(a0)
        dist2,_=grow(b0)
        directions.insert(0,np.array([dist[i]-dist2[i] for i in ids]))
        # Only evaluate angle cuts as candidates, never mark them sharp.
        for limit in (0.50,0.86,0.98):
            links={i:[j for j in self.link[i] if j in pool and self.normals[i]@self.normals[j]>limit] for i in ids}
            parts=tuple(sorted(groups(ids,links)))
            if 1<len(parts)<=3 and parts not in seen:
                seen.add(parts)
                yield parts
        for d in directions:
            lo={i for i,t in zip(ids,d) if t<0}
            if not lo or len(lo)==len(ids):
                lo=set(idx[:len(ids)//2])
            parts=tuple(sorted(list(groups(lo,self.link))+list(groups(set(ids)-lo,self.link))))
            if parts not in seen:
                seen.add(parts)
                yield parts

def solve(s,jobs):
    # Each candidate gets its own vertex indices, with no inherited UV or attributes.
    vertices=[]
    polys=[]
    seams=set()
    order=[]
    for ids,extra in jobs:
        remap={}
        for i in ids:
            f=s.faces[i]
            for v in f:
                if v not in remap:
                    remap[v]=len(vertices)
                    vertices.append(s.xyz[v])
            polys.append([remap[v] for v in f])
            order.append(i)
            for e in boundary(f):
                if e in extra or e in s.hard:
                    seams.add(tuple(sorted(map(remap.get,e))))
    me=bpy.data.meshes.new("trial")
    me.from_pydata(vertices,[],polys)
    me.uv_layers.new()
    for e in me.edges:
        e.use_seam=tuple(sorted(e.vertices)) in seams
    ob=bpy.data.objects.new("trial",me)
    bpy.context.scene.collection.objects.link(ob)
    ob.select_set(True)
    bpy.context.view_layer.objects.active=ob
    try:
        assert bpy.ops.object.mode_set.poll()
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        if not bpy.ops.uv.unwrap.poll() or 'FINISHED' not in bpy.ops.uv.unwrap(method='ANGLE_BASED',margin=0.0001):
            raise RuntimeError("Unwrap failed")
        bpy.ops.object.mode_set(mode='OBJECT')
        uv=np.empty((len(me.loops),2),np.float32)
        me.uv_layers.active.uv.foreach_get('vector',uv.ravel())
        if not hasattr(s,'tris'):
            s.tris=defaultdict(list)
            s.normals=np.empty((len(order),3))
            s.centers=np.empty_like(s.normals)
            for f,i in zip(me.polygons,order):
                s.normals[i]=f.normal
                s.centers[i]=f.center
            for t in me.loop_triangles:
                f=me.polygons[t.polygon_index]
                i=order[f.index]
                s.tris[i].append([s.corners[i][v-f.loop_start] for v in t.loops])
            s.init_metric()
    finally:
        if ob.mode!='OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        bpy.data.objects.remove(ob,do_unlink=True)
        bpy.data.meshes.remove(me)
    start=0
    for ids,extra in jobs:
        ci=[v for i in ids for v in s.corners[i]]
        xy=uv[start:start+len(ci)].astype(float)
        c=s.measure(ids,xy,extra)
        # A failed closed-surface unwrap can silently return unrelated per-face UVs.
        local={i:k for k,i in enumerate(ci)}
        endpoints={}
        for i in ids:
            for v,w in boundary(s.faces[i]):
                if (v,w) in s.hard or (v,w) in extra:continue
                for a in (v,w):
                    idx=local[s.corners[i][s.faces[i].index(a)]]
                    old=endpoints.setdefault((v,w,a),idx)
                    if old!=idx and (abs(xy[idx,0]-xy[old,0])>1e-9 or abs(xy[idx,1]-xy[old,1])>1e-9):
                        c.fail=True
        yield c
        start+=len(ci)

