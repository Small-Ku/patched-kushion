"""Render Knit artwork from procedural scene and app recipe.

Run with Blender's Python, not the build pipeline's Python.
The shared studio and Tube geometry are built from source.
"""
import argparse
import hashlib
import json
import math
import sys
import tomllib
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("--app", choices=["tube", "music", "photos", "instagram", "messenger"], required=True)
parser.add_argument("--textures", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--resolution", type=int, default=1080)
parser.add_argument("--samples", type=int, default=64)
parser.add_argument("--pass", dest="render_pass", choices=["foreground", "shadow", "both"], default="both")
args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
recipe = tomllib.loads((ROOT / "recipes" / (args.app + ".toml")).read_text())
studio = tomllib.loads((ROOT / "studio.toml").read_text())
manifest = json.loads((ROOT / "materials.json").read_text())
for item in manifest["files"]:
    path = args.textures.resolve() / item["name"]
    if hashlib.md5(path.read_bytes()).hexdigest() != item["md5"]:
        raise RuntimeError("Texture checksum mismatch: " + str(path))
sys.path.insert(0,str(ROOT/"generator"))
from scene import build_scene
scene,tube=build_scene(ROOT,args.textures.resolve(),studio,tomllib.loads((ROOT/"recipes/tube.toml").read_text()))
base_mat = tube.active_material
base_tex = tube.modifiers["Knit height - B"].texture
output = args.output.resolve()
output.mkdir(parents=True, exist_ok=True)

def srgb(v):
    return v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4

def color(hexcode):
    return tuple(srgb(int(hexcode[i:i+2],16)/255) for i in (0,2,4)) + (1.,)

def rounded_polygon(points, fraction=.12, samples=8):
    """Quadratic corner rounding, preserving the straight spans."""
    out=[]
    for i,p in enumerate(points):
        prev=points[i-1]; nxt=points[(i+1)%len(points)]
        a=Vector(p).lerp(Vector(prev),fraction)
        b=Vector(p).lerp(Vector(nxt),fraction)
        v=Vector(p)
        for j in range(samples+1):
            t=j/samples
            q=(1-t)**2*a+2*t*(1-t)*v+t*t*b
            out.append(tuple(q))
    return out

def ray_radius(points, origin, direction):
    best=float("inf")
    ox,oy=origin; dx,dy=direction
    for p,q in zip(points,points[1:]+points[:1]):
        ax,ay=p[0]-ox,p[1]-oy
        ex,ey=q[0]-p[0],q[1]-p[1]
        den=dx*ey-dy*ex
        if abs(den)<1e-10: continue
        t=(ax*ey-ay*ex)/den
        u=(ax*dy-ay*dx)/den
        if t>0 and -1e-8<=u<=1+1e-8: best=min(best,t)
    if not math.isfinite(best): raise ValueError("Outline is not radial about its declared origin")
    return best

def make_outline(spec):
    if spec["type"]=="circle":
        return lambda theta: spec["radius"]
    if spec["type"]=="superellipse":
        a,b,p=spec["a"],spec["b"],spec["power"]
        return lambda t: ((abs(math.cos(t))/a)**p+(abs(math.sin(t))/b)**p)**(-1/p)
    if spec["type"]=="bezier":
        pts=[]
        start=Vector(spec["start"])
        for segment in spec["segments"]:
            a,b,c=map(Vector,segment)
            for i in range(32):
                t=i/32
                pts.append(tuple((1-t)**3*start+3*(1-t)**2*t*a+3*(1-t)*t*t*b+t**3*c))
            start=c
        assert (start-Vector(spec["start"])).length<1e-6
    else:
        pts=rounded_polygon(spec["points"],spec.get("round",.12),samples=16)
    return lambda t: ray_radius(pts,(0.,0.),(math.cos(t),math.sin(t)))

def make_patch(spec):
    """Closed radial sections for star-shaped solid and annular glyphs.

    Geometry is app-specific; material and physical UV density are shared.
    Non-star-shaped glyphs should use a separately authored source mesh.
    """
    N=384
    cx,cy=spec.get("center",[0.,0.])
    radius=make_outline(spec["outer"])
    hole=make_outline(spec["hole"]) if "hole" in spec else None
    top=spec.get("height",.31)
    bottom=spec.get("bottom",-.30)
    shoulder=spec.get("shoulder",.16)
    lip=bottom+(top-bottom)*.42
    crown=spec.get("crown",.11)
    rotation=math.radians(spec.get("rotation",0.))
    cs,sn=math.cos(rotation),math.sin(rotation)
    # A spatial distance field gives the same height at the same XY
    # coordinate, independent of radial sampling direction. Smooth the medial
    # axis, where the closest edge changes, to avoid artificial ridges.
    angles=np.arange(N)*math.tau/N
    ro=np.array([radius(t) for t in angles])
    ri=np.array([hole(t) for t in angles]) if hole else np.zeros(N)
    if np.min(ro-ri)<=.025:
        raise ValueError(spec["name"]+" has a pinched section")
    directions=np.stack((np.cos(angles),np.sin(angles)),axis=1)
    boundaries=ro[:,None]*directions
    if hole: boundaries=np.concatenate((boundaries,ri[:,None]*directions))
    extent=float(ro.max())+.20
    G=257
    axis=np.linspace(-extent,extent,G)
    xx,yy=np.meshgrid(axis,axis)
    q=np.stack((xx.ravel(),yy.ravel()),axis=1)
    flat=np.empty(len(q))
    for k in range(0,len(q),1024):
        delta=q[k:k+1024,None,:]-boundaries[None,:,:]
        flat[k:k+1024]=np.sqrt(np.min(np.sum(delta*delta,axis=2),axis=1))
    theta=np.mod(np.arctan2(yy,xx),math.tau)*N/math.tau
    rr=np.hypot(xx,yy)
    outer_grid=np.interp(theta,np.arange(N+1),np.r_[ro,ro[0]])
    inner_grid=np.interp(theta,np.arange(N+1),np.r_[ri,ri[0]])
    signed=flat.reshape(G,G)*np.where((rr<=outer_grid)&(rr>=inner_grid),1.,-1.)
    sigma=spec.get("field_smoothness",.085)/(axis[1]-axis[0])
    k=np.arange(-math.ceil(3*sigma),math.ceil(3*sigma)+1)
    kernel=np.exp(-.5*(k/sigma)**2);kernel/=kernel.sum()
    smooth=np.apply_along_axis(lambda v:np.convolve(v,kernel,mode="same"),0,signed)
    smooth=np.apply_along_axis(lambda v:np.convolve(v,kernel,mode="same"),1,smooth)
    def sample(field,x,y):
        ix=(x+extent)/(2*extent)*(G-1);iy=(y+extent)/(2*extent)*(G-1)
        a=min(G-2,max(0,int(ix)));b=min(G-2,max(0,int(iy)))
        u=ix-a;v=iy-b
        return (1-v)*((1-u)*field[b,a]+u*field[b,a+1])+v*((1-u)*field[b+1,a]+u*field[b+1,a+1])
    def height(x,y):
        raw=max(0.,sample(signed,x,y))
        soft=max(0.,sample(smooth,x,y))
        t=min(1.,raw/.14);t=t*t*(3-2*t)
        d=raw*(1-t)+soft*t
        h=math.sqrt(max(0.,1-math.exp(-2.6*d/shoulder)))
        return lip+(top+crown-lip)*h
    if spec.get("aperture_cdt",False):
        assert hole
        from mathutils.geometry import delaunay_2d_cdt
        def simplify_boundary(poly):
            # Consecutive angular samples on a straight polyline span
            # produce numerically zero-area triangles at the flat underside.
            # Drop only points within 0.00008 units of their neighbour chord.
            pts=list(poly)
            changed=True
            while changed:
                changed=False
                for i in range(len(pts)-1,-1,-1):
                    a,b,c=pts[i-1],pts[i],pts[(i+1)%len(pts)]
                    v=c-a
                    if np.linalg.norm(v)<1e-9:continue
                    t=np.dot(b-a,v)/np.dot(v,v)
                    if 0<t<1 and np.linalg.norm(b-a-t*v)<.00008:
                        pts.pop(i);changed=True
            return np.array(pts)
        outer_pts=simplify_boundary(ro[:,None]*directions)
        inner_pts=simplify_boundary(ri[:,None]*directions)
        boundary=np.concatenate((outer_pts,inner_pts))
        # The potential integrates inverse squared distance along the actual
        # polygon segments. It is smooth throughout the interior, unlike
        # nearest-edge distance at its medial axis.
        starts=boundary
        ends=np.concatenate((np.roll(outer_pts,-1,axis=0),np.roll(inner_pts,-1,axis=0)))
        edges=ends-starts
        lengths=np.linalg.norm(edges,axis=1)
        tangents=edges/lengths[:,None]
        def potential(points):
            result=np.empty(len(points))
            for k in range(0,len(points),512):
                delta=points[k:k+512,None,:]-starts[None,:,:]
                proj=np.sum(delta*tangents[None,:,:],axis=2)
                cross=delta[:,:,0]*tangents[None,:,1]-delta[:,:,1]*tangents[None,:,0]
                perp=np.maximum(np.abs(cross),1e-8)
                integral=(np.arctan((lengths[None,:]-proj)/perp)+np.arctan(proj/perp))/perp
                result[k:k+512]=math.pi/np.maximum(np.sum(integral,axis=1),1e-10)
            return result
        def inside(x,y):
            a=math.atan2(y,x)%math.tau*N/math.tau
            i=int(a)%N;f=a-int(a)
            r=math.hypot(x,y)
            lo=ri[i]*(1-f)+ri[(i+1)%N]*f
            hi=ro[i]*(1-f)+ro[(i+1)%N]*f
            return lo<r<hi
        pts=[Vector(tuple(v)) for v in boundary]
        constraints=[(offset+i,offset+(i+1)%n) for offset,n in ((0,len(outer_pts)),(len(outer_pts),len(inner_pts))) for i in range(n)]
        spacing=.012
        # Staggered interior grid, independent of angular rays.
        for j,y in enumerate(np.arange(-extent,extent,spacing*math.sqrt(3)/2)):
            for x in np.arange(-extent+(j%2)*spacing/2,extent,spacing):
                if inside(x,y) and sample(signed,x,y)>.008:
                    pts.append(Vector((x,y)))
        points,cdt_edges,triangles,_,edge_orig,_=delaunay_2d_cdt(pts,constraints,[],0,1e-5,True)
        # Classify against the exact constrained line segments, not an
        # interpolated polar radius (which can misclassify tiny border faces).
        centers=np.array([tuple(sum((points[i] for i in f),Vector((0.,0.)))/len(f)) for f in triangles])
        def polygon_contains(poly):
            a=poly;b=np.roll(poly,-1,axis=0)
            selected=np.empty(len(centers),dtype=bool)
            for k in range(0,len(centers),1024):
                x=centers[k:k+1024,0,None];y=centers[k:k+1024,1,None]
                crosses=(a[None,:,1]>y)!=(b[None,:,1]>y)
                dy=b[:,1]-a[:,1]
                xcross=a[:,0]+(y-a[:,1])*(b[:,0]-a[:,0])/np.where(abs(dy)>1e-12,dy,1.)
                selected[k:k+1024]=np.sum(crosses & (x<xcross),axis=1)%2==1
            return selected
        selected=polygon_contains(outer_pts)&~polygon_contains(inner_pts)
        # Flood each region across unconstrained edges; classify by the
        # largest triangle in that region, avoiding boundary sliver centroids.
        barrier={tuple(sorted(e)) for e,orig in zip(cdt_edges,edge_orig) if orig}
        adj=[[] for _ in triangles]
        owner={}
        for i,f in enumerate(triangles):
            for a,b in zip(f,f[1:]+f[:1]):
                edge=tuple(sorted((a,b)))
                if edge in barrier:continue
                if edge in owner:
                    j=owner[edge];adj[i].append(j);adj[j].append(i)
                else:owner[edge]=i
        seen=set();top_faces=[]
        def area(i):
            a,b,c=(points[j] for j in triangles[i])
            return abs((b-a).cross(c-a))
        for i in range(len(triangles)):
            if i in seen:continue
            stack=[i];seen.add(i);region=[]
            while stack:
                j=stack.pop();region.append(j)
                for k in adj[j]:
                    if k not in seen:seen.add(k);stack.append(k)
            if selected[max(region,key=area)]:
                top_faces.extend(tuple(triangles[j]) for j in region)
        print("CDT region min area",min(abs((points[f[1]]-points[f[0]]).cross(points[f[2]]-points[f[0]])) for f in top_faces),flush=True)
        counts={}
        for f in top_faces:
            for a,b in zip(f,f[1:]+f[:1]):
                edge=tuple(sorted((a,b)));counts[edge]=counts.get(edge,0)+1
        assert all(n in (1,2) for n in counts.values())
        border=[e for e,n in counts.items() if n==1]
        border_ids={i for edge in border for i in edge}
        from collections import Counter
        assert all(n==2 for n in Counter(i for e in border for i in e).values()),"Non-simple CDT boundary"
        used=sorted({i for f in top_faces for i in f})
        remap={i:j for j,i in enumerate(used)}
        coords=np.array([tuple(points[i]) for i in used])
        d=potential(coords)
        verts=[];weights=[];radial=[]
        for j,(x,y) in enumerate(coords):
            is_edge=used[j] in border_ids
            h=0. if is_edge else math.sqrt(max(0.,1-math.exp(-3.6*d[j]/shoulder)))
            z=lip+(top+crown-lip)*h
            # A smooth physical-distance fade protects the aperture lip
            # from the normal and displacement maps.
            q=0. if is_edge else min(1.,max(0.,sample(signed,x,y))/.16)
            w=q*q*(3-2*q)
            xx,yy=cx+x,cy+y
            verts.append((cs*xx-sn*yy,sn*xx+cs*yy,z));weights.append(w);radial.append(0.)
        count=len(verts)
        verts.extend((x,y,bottom) for x,y,z in verts[:count])
        weights.extend([0.]*count);radial.extend([0.]*count)
        faces=[tuple(remap[i] for i in f) for f in top_faces]
        faces.extend(tuple(remap[i]+count for i in reversed(f)) for f in top_faces)
        for a,b in border:
            a,b=remap[a],remap[b]
            faces.append((a,b,b+count,a+count))
        print("CDT aperture",count,len(top_faces),len(border),flush=True)
    else:
        verts=[];weights=[];radial=[]
        for i,t in enumerate(angles):
            ux,uy=directions[i]
            outer=float(ro[i]);inner=float(ri[i]) if hole else .0008
            width=outer-inner
            rows=[]
            def append(r,z,w):
                x,y=cx+r*ux,cy+r*uy
                rows.append((cs*x-sn*y,sn*x+cs*y,z,w,r/outer))
            if hole:
                for j in range(13):
                    f=j/12
                    append(inner,bottom+(lip-bottom)*f,0.)
            else:
                append(inner,height(inner*ux,inner*uy),1.)
            # Cosine sampling resolves the near-vertical lip on both boundaries.
            for j in range(1,97):
                f=(1-math.cos(math.pi*j/96))*.5
                r=inner+width*f
                z=lip if j==96 else height(r*ux,r*uy)
                w=min(1.,(r-inner)/.09) if hole else 1.
                append(r,z,w)
            # Rounded underside closes the body without adding another top ridge.
            so=min(shoulder,width*.42)
            for j in range(1,17):
                f=j/16
                append(outer-so*.4*(1-math.cos(math.pi*f/2)),lip+(bottom-lip)*math.sin(math.pi*f/2),1-f)
            if not hole:
                append(inner,bottom,0.)
            per=len(rows)
            for x,y,z,w,r in rows:
                verts.append((x,y,z));weights.append(w);radial.append(r)
        faces=[]
        for i in range(N):
            ni=(i+1)%N
            for j in range(per-1):
                faces.append((i*per+j,ni*per+j,ni*per+j+1,i*per+j+1))
            if hole:
                faces.append((i*per+per-1,ni*per+per-1,ni*per,i*per))
        if not hole:
            faces.append(tuple(i*per for i in reversed(range(N))))
            faces.append(tuple(i*per+per-1 for i in range(N)))
    mesh=bpy.data.meshes.new(spec["name"])
    mesh.from_pydata(verts,[],faces);mesh.update()
    bm=bmesh.new();bm.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(bm,faces=bm.faces)
    assert all(e.is_manifold for e in bm.edges), spec["name"]
    bad=[f for f in bm.faces if f.calc_area()<=1e-12]
    if bad: print("BAD",len(bad),[(f.calc_area(),[tuple(v.co) for v in f.verts]) for f in bad[:5]],flush=True)
    assert not bad, spec["name"]
    bm.to_mesh(mesh);bm.free()
    obj=bpy.data.objects.new(spec["name"],mesh);scene.collection.objects.link(obj)
    mat=base_mat.copy()
    mat.name=spec["name"]+" | knit"
    bsdf=next(n for n in mat.node_tree.nodes if n.type=="BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value=color(spec["color"])
    mesh.materials.append(mat)
    mask=mesh.attributes.new(name="kp_fabric_mask",type="FLOAT",domain="POINT")
    group=obj.vertex_groups.new(name="Knit exterior only")
    for i,w in enumerate(weights):
        mask.data[i].value=w
        if w>0:group.add([i],w,"REPLACE")
    uv=mesh.uv_layers.new(name="Poly Haven planar knit")
    for loop in mesh.loops:
        p=mesh.vertices[loop.vertex_index].co
        uv.data[loop.index].uv=(.5+p.x*studio["material"]["uv_per_unit"],.5+p.y*studio["material"]["uv_per_unit"])
    for p in mesh.polygons:p.use_smooth=True
    sub=obj.modifiers.new("Knit sampling resolution","SUBSURF")
    sub.subdivision_type="SIMPLE";sub.levels=1;sub.render_levels=2
    disp=obj.modifiers.new("Knit height","DISPLACE")
    disp.texture=base_tex;disp.texture_coords="UV";disp.uv_layer=uv.name
    disp.direction="NORMAL";disp.vertex_group=group.name;disp.mid_level=.5
    disp.strength=studio["material"]["displacement"]
    return obj

def make_optical_lens(spec):
    """One closed surface of revolution with a padded knit bezel and optical centre.

    Profile controls define real lens relief; the material transition does not
    introduce a mesh seam. The optical centre uses a smooth dielectric coat over a textile substrate;
    the adaptive foreground remains opaque within the lens.
    """
    R=spec["outer"]["radius"]
    N=320
    profile=np.array(spec["profile"],dtype=float)
    shoulder=spec.get("rounded_bezel")
    if shoulder:
        shoulder_start,shoulder_peak,shoulder_lip=shoulder
        assert profile[-1,0]==shoulder_start and profile[-1,1]==shoulder_peak
    def z_at(t):
        if shoulder and t>=shoulder_start:
            u=(t-shoulder_start)/(1.-shoulder_start)
            return shoulder_lip+(shoulder_peak-shoulder_lip)*math.sqrt(max(0.,1-u*u))
        # Monotone cubic Hermite interpolation; zero slopes at extrema.
        x=profile[:,0];y=profile[:,1]
        slopes=np.diff(y)/np.diff(x)
        m=np.zeros(len(x))
        for j in range(1,len(x)-1):
            if slopes[j-1]*slopes[j]>0:
                m[j]=2/(1/slopes[j-1]+1/slopes[j])
        j=max(0,min(len(x)-2,int(np.searchsorted(x,t)-1)))
        h=x[j+1]-x[j];u=(t-x[j])/h
        return ((2*u**3-3*u*u+1)*y[j]+(u**3-2*u*u+u)*h*m[j]
                +(-2*u**3+3*u*u)*y[j+1]+(u**3-u*u)*h*m[j+1])
    if shoulder:
        rings=sorted(set(np.linspace(.006,shoulder_start,120).tolist()+profile[1:,0].tolist()
                         +[shoulder_start+(1-shoulder_start)*math.sin(math.pi/2*j/48) for j in range(1,49)]))
    else:
        rings=sorted(set(np.linspace(.006,1.,145).tolist()+profile[1:,0].tolist()))
    # Avoid almost coincident rings at profile knots.
    rings=[t for i,t in enumerate(rings) if i==0 or t-rings[i-1]>.00015]
    if rings[-1]<1.:rings.append(1.)
    verts=[(0.,0.,z_at(0.))]
    for t in rings:
        for i in range(N):
            a=math.tau*i/N
            verts.append((R*t*math.cos(a),R*t*math.sin(a),z_at(t)))
    # Rounded lower shoulder, closed bottom.
    bottom=spec["bottom"]
    lip=z_at(1.)
    for j in range(1,17):
        a=math.pi/2*j/16
        for i in range(N):
            t=math.tau*i/N
            r=R*(1.-.13*(1-math.cos(a)))
            verts.append((r*math.cos(t),r*math.sin(t),lip+(bottom-lip)*math.sin(a)))
    faces=[(0,1+i,1+(i+1)%N) for i in range(N)]
    M=len(rings)+16
    for j in range(M-1):
        for i in range(N):
            ni=(i+1)%N
            faces.append((1+j*N+i,1+(j+1)*N+i,1+(j+1)*N+ni,1+j*N+ni))
    faces.append(tuple(1+(M-1)*N+i for i in reversed(range(N))))
    mesh=bpy.data.meshes.new(spec["name"]);mesh.from_pydata(verts,[],faces);mesh.update()
    bm=bmesh.new();bm.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(bm,faces=bm.faces)
    assert all(e.is_manifold for e in bm.edges)
    assert all(f.calc_area()>1e-12 for f in bm.faces)
    bm.to_mesh(mesh);bm.free()
    obj=bpy.data.objects.new(spec["name"],mesh);scene.collection.objects.link(obj)
    mat=base_mat.copy();mat.name=spec["name"]+" | knit and optics"
    nodes=mat.node_tree.nodes;links=mat.node_tree.links
    knit=next(n for n in nodes if n.type=="BSDF_PRINCIPLED")
    knit.inputs["Base Color"].default_value=color(spec["color"])
    out=next(n for n in nodes if n.type=="OUTPUT_MATERIAL")
    optics=nodes.new("ShaderNodeBsdfPrincipled")
    optics.label="Reflective coated optics"
    optics.inputs["Roughness"].default_value=spec.get("optical_roughness",.22)
    optics.inputs["Metallic"].default_value=.18
    optics.inputs["IOR"].default_value=1.48
    optics.inputs["Coat Weight"].default_value=1.
    optics.inputs["Coat Roughness"].default_value=.12
    rgb=nodes.new("ShaderNodeAttribute");rgb.attribute_name="kp_optic_color"
    # The knit pattern belongs to the substrate under the smooth dielectric
    # coat. Keep the coat normal independent of the textile bump so its
    # highlights remain glass-like. No geometric displacement on optics.
    core=nodes.new("ShaderNodeAttribute");core.attribute_name="kp_optic_core"
    height=next(n for n in nodes if n.type=="TEX_IMAGE" and n.image==base_tex.image)
    contrast=nodes.new("ShaderNodeMapRange");contrast.label="Under-glass yarn tonal relief"
    contrast.inputs["From Min"].default_value=.12
    contrast.inputs["From Max"].default_value=.9
    contrast.inputs["To Min"].default_value=.40
    contrast.inputs["To Max"].default_value=1.60
    links.new(height.outputs["Color"],contrast.inputs["Value"])
    mul=nodes.new("ShaderNodeMixRGB");mul.blend_type="MULTIPLY"
    links.new(core.outputs["Fac"],mul.inputs[0])
    links.new(rgb.outputs["Color"],mul.inputs[1])
    links.new(contrast.outputs["Result"],mul.inputs[2])
    links.new(mul.outputs[0],optics.inputs["Base Color"])
    bump=nodes.new("ShaderNodeBump");bump.label="Buried yarn micro-relief"
    bump.inputs["Distance"].default_value=.012
    links.new(height.outputs["Color"],bump.inputs["Height"])
    strength=nodes.new("ShaderNodeMath");strength.operation="MULTIPLY"
    strength.inputs[1].default_value=.25
    links.new(core.outputs["Fac"],strength.inputs[0])
    links.new(strength.outputs[0],bump.inputs["Strength"])
    links.new(bump.outputs["Normal"],optics.inputs["Normal"])
    geom=nodes.new("ShaderNodeNewGeometry")
    links.new(geom.outputs["Normal"],optics.inputs["Coat Normal"])
    factor=nodes.new("ShaderNodeAttribute");factor.attribute_name="kp_optic_mix"
    mix=nodes.new("ShaderNodeMixShader")
    links.new(factor.outputs["Fac"],mix.inputs[0])
    links.new(knit.outputs["BSDF"],mix.inputs[1]);links.new(optics.outputs["BSDF"],mix.inputs[2])
    links.new(mix.outputs[0],out.inputs["Surface"])
    mesh.materials.append(mat)
    mask=mesh.attributes.new(name="kp_fabric_mask",type="FLOAT",domain="POINT")
    blend=mesh.attributes.new(name="kp_optic_mix",type="FLOAT",domain="POINT")
    core_attr=mesh.attributes.new(name="kp_optic_core",type="FLOAT",domain="POINT")
    rgbattr=mesh.color_attributes.new(name="kp_optic_color",type="FLOAT_COLOR",domain="POINT")
    group=obj.vertex_groups.new(name="Knit exterior only")
    def smoothstep(t):
        t=max(0.,min(1.,t));return t*t*(3-2*t)
    palette=spec["optical_palette"]
    pr=[v[0] for v in palette]
    pc=np.array([color(v[1])[:3] for v in palette])
    for v in mesh.vertices:
        x,y,z=v.co
        r=math.hypot(x,y)/R
        is_top=v.index<=len(rings)*N
        f=1.-smoothstep((r-.67)/.075) if is_top else 0.
        if is_top:
            w=1.-f
        else:
            # Fade along the rounded lower return, not at the widest lip.
            j=(v.index-1-len(rings)*N)//N+1
            w=1.-smoothstep(j/16)
        core_attr.data[v.index].value=(spec.get("core_strength",.85)*(1.-.5*smoothstep((r-.22)/.42))) if is_top else 0.
        mask.data[v.index].value=w
        blend.data[v.index].value=f
        if w>0:group.add([v.index],w,"REPLACE")
        c=np.array([np.interp(r,pr,pc[:,j]) for j in range(3)])
        # Broad asymmetric coating hues, not painted hard white highlights.
        a=math.atan2(y,x)
        strength=smoothstep((r-.19)/.22)*(1.-smoothstep((r-.57)/.13))
        teal=max(0.,math.cos(a-2.1))**3
        violet=max(0.,math.cos(a+.85))**3
        c+=strength*(teal*np.array([.005,.035,.048])+violet*np.array([.047,.009,.065]))
        rgbattr.data[v.index].color=(*np.clip(c,0.,1.),1.)
    uv=mesh.uv_layers.new(name="Poly Haven planar knit")
    for loop in mesh.loops:
        v=mesh.vertices[loop.vertex_index].co
        uv.data[loop.index].uv=(.5+v.x*studio["material"]["uv_per_unit"],.5+v.y*studio["material"]["uv_per_unit"])
    for f in mesh.polygons:f.use_smooth=True
    sub=obj.modifiers.new("Knit sampling resolution","SUBSURF")
    sub.subdivision_type="SIMPLE";sub.levels=1;sub.render_levels=2
    disp=obj.modifiers.new("Knit height","DISPLACE")
    disp.texture=base_tex;disp.texture_coords="UV";disp.uv_layer=uv.name
    disp.direction="NORMAL";disp.vertex_group=group.name;disp.mid_level=.5
    disp.strength=studio["material"]["displacement"]
    print("Optical lens",len(mesh.vertices),len(mesh.polygons),flush=True)
    return obj

if args.app=="tube":
    objects=[tube]
else:
    objects=[make_optical_lens(spec) if spec.get("optical_lens") else make_patch(spec) for spec in recipe["patches"]]
    scale=recipe.get("scale",1.)
    if scale!=1.:
        for obj in objects:
            for vert in obj.data.vertices:
                vert.co.x*=scale
                vert.co.y*=scale
            uv=obj.data.uv_layers["Poly Haven planar knit"]
            for loop in obj.data.loops:
                p=obj.data.vertices[loop.vertex_index].co
                uv.data[loop.index].uv=(.5+p.x*studio["material"]["uv_per_unit"],.5+p.y*studio["material"]["uv_per_unit"])
    bpy.data.objects.remove(tube,do_unlink=True)

# Keep the exact accepted Tube camera. Other recipes must fit the same
# common studio and 66dp safe circle; export validates the visible alpha.
scene.render.engine="CYCLES"
scene.render.film_transparent=True
scene.render.image_settings.file_format="PNG"
scene.render.image_settings.color_mode="RGBA"
scene.render.image_settings.color_depth="8"
scene.render.resolution_x=scene.render.resolution_y=args.resolution
scene.render.resolution_percentage=100
scene.cycles.samples=args.samples
scene.cycles.seed=0

def render(name):
    scene.render.filepath=str(output/(name+".png"))
    bpy.ops.render.render(write_still=True)

if args.render_pass in ("foreground","both"):
    render("foreground")
if args.render_pass in ("shadow","both"):
    dg=bpy.context.evaluated_depsgraph_get()
    bottoms=[]
    for o in objects:
        ev=o.evaluated_get(dg);mesh=ev.to_mesh()
        try:bottoms.append(min((ev.matrix_world@v.co).z for v in mesh.vertices))
        finally:ev.to_mesh_clear()
        o.visible_camera=False;o.visible_shadow=True
    bpy.ops.mesh.primitive_plane_add(size=30,location=(0,0,min(bottoms)-.005))
    plane=bpy.context.object;plane.name="Flat shadow receiver";plane.is_shadow_catcher=True
    mat=bpy.data.materials.new("Neutral shadow receiver");mat.use_nodes=True
    bsdf=mat.node_tree.nodes.get("Principled BSDF");bsdf.inputs["Base Color"].default_value=(.8,.8,.8,1)
    bsdf.inputs["Roughness"].default_value=1.;plane.data.materials.append(mat)
    light=bpy.data.objects["Broad light from upper left"]
    dist=light.location.length;az=math.atan2(light.location.y,light.location.x)
    theta=math.radians(studio["shadow"]["angle_from_vertical"])
    light.location=dist*Vector((math.sin(theta)*math.cos(az),math.sin(theta)*math.sin(az),math.cos(theta)))
    light.rotation_euler=(-light.location).to_track_quat("-Z","Y").to_euler()
    render("shadow")
print("KNIT_RENDER_OK",args.app,flush=True)
