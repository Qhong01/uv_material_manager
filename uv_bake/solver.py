import math
from .charts import solve,bridge

from .grid import grid,rectangle
from .axis import straighten
from .strips import beams,long_strip,capped,paired_cap,toroidal
from .panels import wheel,shell,relief,collar
from .profile import splits
from itertools import chain

def refine(s,c):
    if len(c.ids)>1 and (c.fail or c.fill<.96 or c.stretch>.03):
        g=grid(s,c)
        if g and not g.fail and (c.fail or g.stretch<=c.stretch+(.12 if c.fill<.7 and c.stretch>.005 else .025) and g.strain<c.strain+.28):
            return g
        rect=rectangle(s,c)
        if rect and not rect.fail and rect.stretch<c.stretch+.02 and rect.strain<c.strain+.23:
            return rect
    return c

def search(s):
    current=list(solve(s,[(ids,set()) for ids in s.initial]))
    yield 'hard',current
    mean=sum(c.area for c in current)/len(current)
    reserved=[]
    todo=[]
    for c in current:
        fixed=wheel(s,c) or shell(s,c) or collar(s,c)
        if fixed:
            reserved.extend(fixed)
            continue
        if len(c.ids)>4 and not c.fail and c.strain<.17 and c.stretch<.09 and c.fill>.23 and not (c.fill<.82 and all(len(s.faces[i])==4 for i in c.ids)):
            reserved.append(refine(s,c))
            continue
        ring=toroidal(s,c)
        if ring:
            reserved.append(ring)
            continue
        fixed=long_strip(s,c) or beams(s,c) or capped(s,c) or paired_cap(s,c)
        if fixed:
            reserved.extend(fixed)
            continue
        if len(c.ids)>=12 and not c.fail and c.fill<.93:
            regular=grid(s,c)
            if regular and not regular.fail and regular.fill>.998 and regular.strain<.245 and regular.stretch<.46:
                reserved.append(regular)
                continue
        if len(c.ids)>=5 and (c.fail or c.fill<.82):
            path=bridge([s.faces[j] for j in c.ids],s.xyz)
            if path:
                c.extra=path
                g=grid(s,c)
                c.extra=set()
                if g and not g.fail and g.fill>.97 and g.strain<.46 and (g.stretch<.45 and (len(c.ids)>30 or g.strain<.24) or g.strain<.235 or c.fail) and (c.stretch>.005 or g.stretch<.10 or c.fail):
                    reserved.append(g)
                    continue
        if not c.fail and c.strain<.17 and c.stretch<.09 and c.fill>.23 and len(c.ids)>4:
            reserved.append(refine(s,c))
            continue
        opened=relief(s,c)
        if opened:
            reserved.extend(opened)
            continue
        todo.append(refine(s,c))
    current=todo
    for step in range(16):
        jobs={}
        options={}
        for i,c in enumerate(current):
            if getattr(c,'done',False):continue
            c.done=True
            if len(c.ids)<2 or not(c.fail or c.stretch>.12 or c.strain>.34 or (c.fill<.78 and len(c.ids)>6) or c.fill<.36):continue
            parts=[]
            if not c.extra and not getattr(c,'tried',False):
                c.tried=True
                path=bridge([s.faces[j] for j in c.ids],s.xyz)
                if path:
                    jobs[c.ids]=path
                    parts.append([c.ids])
            if step or not parts:
                for sub in chain(s.partition(c.ids,c.fail or c.stretch>.25),splits(s,c)):
                    if len(sub)>3:continue
                    for ids in sub:jobs.setdefault(ids,set())
                    parts.append(sub)
            options[i]=parts
        if not jobs:break
        found=dict(zip(jobs,(refine(s,c) for c in solve(s,list(jobs.items())))))
        update=[]
        for i,c in enumerate(current):
            def cost(charts):
                budget=.35 if c.fill<.18 else .64
                score=budget*(len(charts)-1)+.6*sum(len(t.ids)<=2 for t in charts if len(c.ids)>3)
                for t in charts:
                    score+=t.area/c.area*(1000*t.fail+1.25*t.stretch+.75*t.strain+1.15*(1-t.fill)+.065/max(t.fill,.075))
                    score+=.008*sum(s.length[k] for k in t.extra)/math.sqrt(c.area)
                if len(charts)>1:
                    owner={f:k for k,t in enumerate(charts) for f in t.ids}
                    length=sum(s.length[e] for f in owner for j,e in s.link[f].items() if j in owner and owner[f]<owner[j])
                    score+=(.03 if c.area>12*mean else .11)*length/math.sqrt(c.area)
                return score
            choices=[[c]]+[[found[j] for j in part] for part in options.get(i,[])]
            if c.fail and len(choices)>1:choices.pop(0)
            if len(choices)==2 and len(choices[1])==1:c.done=False
            update.extend(min(choices,key=cost))
        current=update
        yield str(step),current+reserved

    from .junction import simplify
    owner={i:k for k,p in enumerate(s.initial) for i in p}
    batches={}
    for t in current:
        batches.setdefault(owner[t.ids[0]],[]).append(t)
    for parts in batches.values():
        merged=simplify(s,parts) if len(parts)==3 and min(len(p.ids) for p in parts)>50 else None
        reserved.extend(merged or parts)
    from .bands import flatten
    yield 'aligned',[flatten(s,straighten(s,c)) for c in reserved]

