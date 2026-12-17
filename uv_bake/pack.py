import numpy as np
"""Pack padded chart rectangles with right-angle rotation into per-object previews."""
import math

def normal(charts):
    dims=[tuple(map(float,c.uv.max(0))) for c in charts]
    area=sum(w*h for w,h in dims)
    side=math.sqrt(area)
    gap=side*.0015
    best=float('inf')
    for key in (max,lambda d:d[0]*d[1]):
        order=sorted(range(len(charts)),key=lambda i:key(dims[i]),reverse=True)
        for factor in (1.01,1.06,1.12,1.2,1.33,1.5):
            limit=max(side*factor,max(map(max,dims))+2*gap)
            free=[(gap,gap,limit-gap,limit*4)]
            pos={}
            used=0
            for i in order:
                w,h=dims[i]
                w+=gap
                h+=gap
                pick=None
                for k,(x,y,W,H) in enumerate(free):
                    for a,b,r in ((w,h,False),(h,w,True)):
                        if a<=W+1e-12 and b<=H+1e-12:
                            score=(min(W-a,H-b),max(W-a,H-b),y+b,k,r,a,b)
                            if pick is None or score<pick:pick=score
                if pick is None:break
                _,_,_,k,r,a,b=pick
                x,y,W,H=free.pop(k)
                pos[i]=(x,y,r)
                used=max(used,x+a,y+b)
                if used>=best:break
                if W-a>H-b:
                    free.extend([(x+a,y,W-a,H),(x,y+b,a,H-b)])
                else:
                    free.extend([(x+a,y,W-a,b),(x,y+b,W,H-b)])
                free=[p for p in free if min(p[2:])>gap]
            else:
                best=used
                offsets=pos
            if len(charts)>600 and best<limit:break
    if not math.isfinite(best):raise ValueError('Cannot fit rectangles')
    for i,c in enumerate(charts):
        x,y,r=offsets[i]
        uv=c.uv.copy()
        if r:
            uv[:,0],uv[:,1]=c.uv[:,1],dims[i][0]-c.uv[:,0]
        yield (uv+(x,y))/best

def layout(charts):
    # Group fine trims on a common horizontal shelf above the main panels.
    standard=list(normal(charts))
    if len(charts)<6 or len(charts)>600:return standard
    size=[t.uv.max(0) for t in charts]
    trims=[i for i,(w,h) in enumerate(size) if h>7*w]
    regular=[i for i,(w,h) in enumerate(size) if h<=7*w]
    if not trims or not regular:return standard
    side=math.sqrt(sum(w*h for w,h in size))
    gap=.002*side
    panels=list(normal([charts[i] for i in regular]))
    scale=max(size[regular[0]])/max(panels[0].max(0)-panels[0].min(0))
    results=[None]*len(charts)
    for i,uv in zip(regular,panels):results[i]=uv*scale
    top=max(results[i][:,1].max() for i in regular)+gap
    width=max(scale,max(size[i][1] for i in trims)+gap*2)
    rows=[]
    for i in sorted(trims,key=lambda i:-size[i][0]):
        h,w=size[i]
        row=next((r for r in rows if r[0]+gap+w<=width),None)
        if row is None:
            row=[gap,top]
            rows.append(row)
            top+=h+gap
        t=charts[i].uv
        results[i]=np.column_stack((t[:,1],h-t[:,0]))+row
        row[0]+=w+gap
    bound=max(width,top)
    if bound>1.05*max(size[0])/max(standard[0].max(0)-standard[0].min(0)):return standard
    return [xy/bound for xy in results]

