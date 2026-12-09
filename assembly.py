"""API5 component insertion, API7 assembly structure and placement."""
from pathlib import Path
import math
from cad3d import finite


class AssemblyMixin:
    def _update_component_origin(self,component,position):
        values=[finite(v) for v in position]
        if not component.Placement.SetOrigin(*values):
            raise RuntimeError('Placement.SetOrigin failed')
        native=bool(component.UpdatePlacement(True))
        actual=component.Placement.GetOrigin()
        if not actual[0] or not all(math.isclose(a,b,abs_tol=1e-7) for a,b in zip(actual[1:],values)):
            raise RuntimeError('Component origin readback differs from requested placement')
        return [] if native else ['UpdatePlacement returned false; origin readback matches. Verify assembly image and rebuild.']

    def _assembly7(self):
        import win32com.client as com
        doc=self.active()
        if doc.DocumentType not in (5,7):
            raise ValueError('Active assembly required')
        return com.CastTo(doc,'IKompasDocument3D')

    def get_assembly_tree(self,max_depth=10,limit=1000):
        if not 0<=max_depth<=50 or not 1<=limit<=10000:
            raise ValueError('max_depth must be 0..50, limit 1..10000')
        import win32com.client as com
        top=self._assembly7().TopPart
        count=0
        def node(part,depth):
            nonlocal count
            count+=1
            row={'object_id':self.registry.put(part,self._scope(),'component'),'name':part.Name,
                 'file':part.FileName,'marking':part.Marking,'fixed':bool(part.Fixed),
                 'hidden':bool(part.Hidden),'children':[]}
            placement=part.Placement
            row['origin_mm']=self._encode(placement.GetOrigin())
            row['axes']={'x':self._encode(placement.GetVector(71)),
                         'y':self._encode(placement.GetVector(72)),
                         'z':self._encode(placement.GetVector(73))}
            if depth<max_depth:
                for i in range(part.Parts.Count):
                    if count>=limit: break
                    row['children'].append(node(com.CastTo(part.Parts.Item(i),'IPart7'),depth+1))
            return row
        return {'success':True,'tree':node(top,0),'nodes_returned':count,'truncated':count>=limit,
                'warnings':['Component placements are relative to their parent assembly']}

    def add_component(self,path,position=(0,0,0),external=True):
        import pythoncom
        import win32com.client as com
        assembly=self._assembly7()
        target=Path(path).expanduser().resolve(strict=True)
        if len(position)!=3:
            raise ValueError('position=[x,y,z] in mm')
        position=[finite(v) for v in position]
        if target.suffix.lower() not in ('.m3d','.a3d'):
            raise ValueError('Component source must be .m3d/.a3d')
        d3=self.kompas.ActiveDocument3D
        part=d3.GetPart(-1)
        before=assembly.TopPart.Parts.Count
        if not d3.SetPartFromFile(str(target),part,bool(external)):
            raise RuntimeError('SetPartFromFile failed')
        pythoncom.PumpWaitingMessages()
        components=assembly.TopPart.Parts
        if components.Count<=before:
            raise RuntimeError('Component count did not increase')
        component=com.CastTo(components.Item(components.Count-1),'IPart7')
        component.Fixed=False
        warnings=self._update_component_origin(component,position)
        self.registry.invalidate_topology(self._scope())
        return {'success':True,'component_id':self.registry.put(component,self._scope(),'component'),
                'name':component.Name,'source':str(target),'position_mm':list(position),'warnings':warnings}

    def _component_bodies(self,part7):
        """API7 component -> API5 ksPart (TransferInterface ksAPI5Auto), its gabarit and solid bodies."""
        kp=self.kompas.TransferInterface(part7,1,0)
        if kp is None or not hasattr(kp,'GetMainBody'):
            raise RuntimeError('TransferInterface did not return an API5 part')
        try:
            g=kp.GetGabarit(True,True)
        except Exception:
            g=kp.GetGabarit(True,True,0.,0.,0.,0.,0.,0.)  # late-bound byref outputs need placeholders
        bounds=[float(v) for v in g[1:7]] if g and g[0] else None
        bodies=[]
        collection=kp.BodyCollection()
        if collection is not None:
            bodies=[collection.GetByIndex(i) for i in range(collection.GetCount())]
        if not bodies and kp.GetMainBody() is not None:
            bodies=[kp.GetMainBody()]
        return bounds,bodies

    def check_interference(self,match='',include_hidden=False,touch=False,max_pairs=5000):
        """Real body intersections between leaf parts of the active assembly (bbox prefilter,
        then ksBody.CheckIntersectionWithBody). Volume type 4 = collision; 1..3 = touching."""
        import win32com.client as com
        if not 1<=max_pairs<=100000:
            raise ValueError('max_pairs must be 1..100000')
        top=self._assembly7().TopPart
        leaves,hidden,unreadable=[],[],[]
        def walk(parts,prefix):
            for i in range(parts.Count):
                part=com.CastTo(parts.Item(i),'IPart7')
                name=prefix+part.Name
                if part.Hidden and not include_hidden:
                    hidden.append(name); continue
                if part.Detail:
                    leaves.append((name,part))
                else:
                    walk(part.Parts,name+'/')
        walk(top.Parts,'')
        items,seen=[],{}
        for name,part in leaves:
            seen[name]=seen.get(name,0)+1
            label=f'{name} #{seen[name]}' if seen[name]>1 else name
            try:
                bounds,bodies=self._component_bodies(part)
            except Exception as exc:
                unreadable.append({'component':label,'message':str(exc)}); continue
            if bounds is None or not bodies:
                unreadable.append({'component':label,'message':'no gabarit or bodies'}); continue
            items.append({'name':label,'bounds':bounds,'bodies':bodies,
                          'component_id':self.registry.put(part,self._scope(),'component')})
        kinds={1:'point',2:'curve',3:'surface_contact',4:'volume'}
        tolerance=-0.01 if touch else 0.01  # touching needs boxes that merely meet
        needle=match.lower()
        collisions,touching,checked,limited=[],[],0,False
        for i in range(len(items)):
            for j in range(i+1,len(items)):
                a,b=items[i],items[j]
                if needle and needle not in a['name'].lower() and needle not in b['name'].lower():
                    continue
                if not all(min(a['bounds'][k+3],b['bounds'][k+3])-max(a['bounds'][k],b['bounds'][k])>tolerance for k in range(3)):
                    continue
                if checked>=max_pairs:
                    limited=True; break
                checked+=1
                types=set()
                for body_a in a['bodies']:
                    for body_b in b['bodies']:
                        result=body_a.CheckIntersectionWithBody(body_b,bool(touch))
                        if result is not None:
                            types|={int(result.GetIntersectionType(k)) for k in range(result.GetCount())}
                pair={'a':a['name'],'b':b['name'],'a_id':a['component_id'],'b_id':b['component_id']}
                if 4 in types:
                    collisions.append(pair)
                elif types:
                    touching.append({**pair,'types':sorted(kinds.get(t,str(t)) for t in types)})
            if limited:
                break
        warnings=['Volume of an overlap is not available from the API; inspect pairs visually',
                  'Expected overlaps: screws in unmodelled threads, press fits, compressed seals']
        if limited:
            warnings.append(f'max_pairs={max_pairs} reached; narrow with match')
        if unreadable:
            warnings.append('Some components could not be checked: see unreadable')
        return {'success':True,'components':len(items),'pairs_checked':checked,'collisions':collisions,
                'touching':touching if touch else len(touching),'hidden_skipped':hidden,'unreadable':unreadable,
                'warnings':warnings}

    def set_component_placement(self,component_id,position,x_axis=None,y_axis=None,fixed=None):
        component=self._entity_handle(component_id)
        if len(position)!=3:
            raise ValueError('position=[x,y,z]')
        if x_axis is not None or y_axis is not None:
            if x_axis is None or y_axis is None or len(x_axis)!=3 or len(y_axis)!=3:
                raise ValueError('Both x_axis/y_axis must contain three coordinates')
            x=[finite(v) for v in x_axis]; y=[finite(v) for v in y_axis]
            nx=math.sqrt(sum(v*v for v in x)); ny=math.sqrt(sum(v*v for v in y))
            if nx<1e-12 or ny<1e-12 or abs(sum(a*b for a,b in zip(x,y))/nx/ny)>1e-6:
                raise ValueError('Component axes must be nonzero and orthogonal')
            x=[v/nx for v in x]; y=[v/ny for v in y]
            z=[x[1]*y[2]-x[2]*y[1],x[2]*y[0]-x[0]*y[2],x[0]*y[1]-x[1]*y[0]]
        values=[finite(v) for v in position]
        was_fixed=bool(component.Fixed)
        component.Fixed=False
        try:
            if x_axis is not None:
                import pythoncom
                from win32com.client import VARIANT
                # SetVector rotates the whole basis at each call. Initialize all
                # axes together with the official SAFEARRAY(double) matrix API.
                matrix=(*x,0.,*y,0.,*z,0.,*values,1.)
                if not component.Placement.InitByMatrix3D(VARIANT(pythoncom.VT_ARRAY|pythoncom.VT_R8,matrix)):
                    raise RuntimeError('Placement.InitByMatrix3D failed')
            warnings=self._update_component_origin(component,values)
            if x_axis is not None:
                for axis,expected in ((71,x),(72,y),(73,z)):
                    actual=component.Placement.GetVector(axis)
                    if not actual[0] or not all(math.isclose(a,b,abs_tol=1e-7) for a,b in zip(actual[1:],expected)):
                        raise RuntimeError('Component axis readback differs from requested orientation')
        finally:
            component.Fixed=was_fixed if fixed is None else bool(fixed)
        self.registry.invalidate_topology(self._scope())
        return {'success':True,'component_id':component_id,'position_mm':list(position),'warnings':warnings}
