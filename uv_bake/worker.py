"""Run in a disposable Blender instance. No .blend files are opened or saved."""
from pathlib import Path
import sys
import json
import bpy
import numpy as np


def run(folder):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from uv_bake.metrics import Model,overlap
    from uv_bake.solver import search
    from uv_bake.pack import layout
    from uv_bake.mirror import pairs
    from bisect import bisect_right
    items,stack=json.loads((folder/'input.json').read_text())
    xyz,faces,hard,starts=[],[],set(),[]
    for name,points,polys,sharp in items:
        starts.append(len(faces))
        off=len(xyz)
        xyz.extend(points)
        faces.extend(tuple(v+off for v in p) for p in polys)
        hard.update(tuple(sorted((v+off,w+off))) for v,w in sharp)
    s=Model(xyz,faces,hard)
    for obj in bpy.context.selected_objects:obj.select_set(False)
    bpy.context.scene.tool_settings.use_uv_select_sync=True
    for stage,charts in search(s):
        print(stage,flush=True)
    grouped=[[] for _ in items]
    for c in charts:
        k=bisect_right(starts,c.ids[0])-1
        if c.fail:raise ValueError(items[k][0]+' 展开失败，请检查硬边或网格')
        grouped[k].append(c)
    results=[]
    for (name,_,polys,_),start,part in zip(items,starts,grouped):
        origin=s.corners[start][0]
        mirrored=pairs(s,part) if stack else {}
        layers={}
        for key,skip in ([('Bake',{}),('Auto',mirrored)] if mirrored else [('Auto',{})]):
            uv=np.full((sum(map(len,polys)),2),np.nan,dtype=np.float32)
            keep=[c for i,c in enumerate(part) if i not in skip]
            for c,xy in zip(keep,layout(keep)):
                uv[np.asarray(c.ci)-origin]=xy
            for i,src in skip.items():
                uv[np.asarray(part[i].ci)-origin]=uv[np.asarray(src)-origin]
            if not np.isfinite(uv).all() or uv.min()<0 or uv.max()>1:
                raise ValueError(name+' UV 越界')
            tris=uv[np.array([tri for c in keep for f in c.ids for tri in s.tris[f]])-origin].astype(float)
            if np.any(np.linalg.det(tris[:,1:]-tris[:,:1])<=0) or overlap(tris):
                raise ValueError(name+' UV 翻转或意外重叠')
            layers[key]=uv.tolist()
        results.append(layers)
    (folder/'result.json').write_text(json.dumps(results))


if __name__=='__main__' and bpy.app.background:
    run(Path(sys.argv[-1]))
