"""Run the unwrap in an isolated process and commit only validated UV maps."""
import json
import subprocess
import tempfile
from pathlib import Path

import bmesh
import bpy


def edit_mesh(mesh):
    bm=bmesh.from_edit_mesh(mesh)
    for seq in (bm.verts,bm.edges,bm.faces):
        seq.ensure_lookup_table()
        seq.index_update()
    return bm


def snapshot(obj):
    mesh=obj.data
    if mesh.is_editmode:
        bm=edit_mesh(mesh)
        points=[v.co[:] for v in bm.verts]
        faces=[tuple(v.index for v in f.verts) for f in bm.faces]
        edges=[tuple(sorted(v.index for v in e.verts)) for e in bm.edges]
        sharp=[edges[e.index] for e in bm.edges if not e.smooth]
        seams=[e.index for e in bm.edges if e.seam]
    else:
        points=[v.co[:] for v in mesh.vertices]
        faces=[f.vertices[:] for f in mesh.polygons]
        edges=[e.key for e in mesh.edges]
        sharp=[e.key for e in mesh.edges if e.use_edge_sharp]
        seams=[e.index for e in mesh.edges if e.use_seam]
    if not faces or not mesh.is_editable or len(mesh.uv_layers)>=8:
        raise ValueError(obj.name+' 无面、只读或 UV 层已满')
    return (obj.name,points,faces,sharp),edges,seams


def cuts(data,coords):
    (_,_,faces,sharp),edges,_=data
    seen={}
    split=set(sharp)
    offset=0
    for f in faces:
        for i,v in enumerate(f):
            w=f[i-1]
            key=min(v,w),max(v,w)
            a,b=coords[offset+i],coords[offset+(i-1)%len(f)]
            values=a+b if v<w else b+a
            prev=seen.setdefault(key,values)
            if any(abs(x-y)>1e-6 for x,y in zip(prev,values)):
                split.add(key)
        offset+=len(f)
    if offset!=len(coords):raise ValueError('UV 面角数量不一致')
    return [i for i,e in enumerate(edges) if e in split]


def commit(objects,data,results):
    from ..uv_manager import UVAutoSync,UVSeamsManager
    saved=[]
    try:
        for obj,record,maps in zip(objects,data,results,strict=True):
            mesh=obj.data
            layers=mesh.uv_layers
            if len(layers)+len(maps)>8:
                raise ValueError(obj.name+' 需要两个空闲 UV 层，可关闭镜像叠放后重试')
            old=mesh.get('_uv_seams_dict')
            saved.append((obj,len(layers),layers.active_index,old,record[2]))
            UVSeamsManager.save_seams_for_uv(obj)
            table=json.loads(mesh.get('_uv_seams_dict','{}'))
            for key,coords in maps.items():
                indices=cuts(record,coords)
                layer=layers.new(name=key,do_init=False)
                if layer is None:raise ValueError(obj.name+' 无法创建 UV 层')
                name=layer.name
                layers.active_index=len(layers)-1
                if mesh.is_editmode:
                    bm=edit_mesh(mesh)
                    uv=bm.loops.layers.uv[name]
                    for loop,xy in zip((l for f in bm.faces for l in f.loops),coords,strict=True):
                        loop[uv].uv=xy
                    bm.normal_update()
                    bmesh.update_edit_mesh(mesh,loop_triangles=False,destructive=False)
                else:
                    from array import array
                    layer.uv.foreach_set('vector',array('f',(x for xy in coords for x in xy)))
                table[name]=indices
            mesh['_uv_seams_dict']=json.dumps(table)
            UVAutoSync.record_active_index(obj.name,layers.active_index)
            UVSeamsManager.set_current_seams(obj,table[layers.active.name])
            mesh.update()
    except Exception:
        for obj,count,index,old,seams in reversed(saved):
            mesh=obj.data
            layers=mesh.uv_layers
            while len(layers)>count:layers.remove(layers[-1])
            if count:layers.active_index=index
            if old is None:mesh.pop('_uv_seams_dict',None)
            else:mesh['_uv_seams_dict']=old
            UVAutoSync.record_active_index(obj.name,index)
            UVSeamsManager.set_current_seams(obj,seams)
        raise


class UV_OT_HardSurfaceAuto(bpy.types.Operator):
    bl_idname='uv.uvmm_hard_surface_auto'
    bl_label='硬表面自动拆 UV'
    bl_description='按硬边展开所选网格的全部面，每个网格独立排布并新建 UV 层。按 Esc 取消计算'
    bl_options={'REGISTER','UNDO'}

    @classmethod
    def poll(cls,context):
        return context.mode in {'OBJECT','EDIT_MESH'} and context.active_object is not None and context.active_object.type=='MESH'

    def execute(self,context):
        self._timer=None
        self._temp=None
        self._proc=None
        try:
            targets=context.objects_in_mode_unique_data if context.mode=='EDIT_MESH' else context.selected_objects
            self._objects=list({o.data:o for o in targets if o.type=='MESH'}.values())
            if not self._objects:raise ValueError('请先选中网格')
            self._data=[snapshot(o) for o in self._objects]
            self._temp=tempfile.TemporaryDirectory(prefix='uvmm_')
            folder=Path(self._temp.name)
            stack=context.scene.um_uv_operation_status.stack_mirrors
            (folder/'input.json').write_text(json.dumps([[d[0] for d in self._data],stack]))
            args=[bpy.app.binary_path,'-b','--factory-startup','--disable-autoexec','--offline-mode',
                  '--python-exit-code','1','--python',str(Path(__file__).with_name('worker.py')),'--',str(folder)]
            with (folder/'log').open('wb') as log:
                self._proc=subprocess.Popen(args,stdout=log,stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if bpy.app.background:
                self._proc.wait()
                return self.finish_job(context)
            wm=context.window_manager
            self._timer=wm.event_timer_add(.2,window=context.window)
            context.workspace.status_text_set('硬表面自动拆 UV 计算中    Esc 取消')
            wm.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        except (RuntimeError,OSError,ValueError,ReferenceError) as exc:
            self.cancel(context)
            self.report({'ERROR'},str(exc))
            return {'CANCELLED'}

    def modal(self,context,event):
        if event.type=='ESC':
            self.cancel(context)
            return {'CANCELLED'}
        if event.type=='TIMER' and self._proc.poll() is not None:
            return self.finish_job(context)
        return {'RUNNING_MODAL'}

    def finish_job(self,context):
        from ..uv_manager import set_uv_status
        try:
            folder=Path(self._temp.name)
            if self._proc.returncode:
                log=(folder/'log').read_text(encoding='utf8',errors='replace')
                print(log[-3000:])
                raise ValueError(next((line for line in log.splitlines() if line.startswith('ValueError:')),'计算失败，原 UV 已保留，请检查网格'))
            results=json.loads((folder/'result.json').read_text())
            if any(snapshot(o)!=d for o,d in zip(self._objects,self._data)):
                raise ValueError('计算期间模型已改变，请重试')
            commit(self._objects,self._data,results)
        except (RuntimeError,OSError,ValueError,ReferenceError,TypeError,KeyError,IndexError) as exc:
            self.report({'ERROR'},str(exc))
            return {'CANCELLED'}
        finally:
            self.cancel(context)
        message=f'已展开 {len(results)} 个网格，{sum("Bake" in r for r in results)} 个含镜像叠放'
        set_uv_status(context,message)
        self.report({'INFO'},message)
        for area in context.screen.areas if context.screen else ():area.tag_redraw()
        return {'FINISHED'}

    def cancel(self,context):
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer=None
            context.workspace.status_text_set(None)
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
            self._proc.wait()
        if self._temp:
            self._temp.cleanup()
            self._temp=None
