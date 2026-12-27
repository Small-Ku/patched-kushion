"""Build the accepted KnitTube section, editable sliders and common studio.

Both boundaries are generated analytically from the Tube recipe.
Run in Blender 5.3.0. No saved Blender scene is required.
"""
import bpy
import bmesh
import math
from outlines import tube_boundaries
from mathutils import Vector

def build_scene(root, assets, studio, recipe):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene=bpy.context.scene
    scene.render.engine="CYCLES"
    scene.cycles.device="CPU"
    scene.cycles.use_denoising=True
    scene.cycles.denoiser="OPENIMAGEDENOISE"
    scene.cycles.adaptive_threshold=.01
    scene.cycles.use_adaptive_sampling=True
    scene.cycles.max_bounces=12
    scene.cycles.transparent_max_bounces=8
    scene.cycles.pixel_filter_type="BLACKMAN_HARRIS"
    scene.cycles.filter_width=1.5
    scene.render.filter_size=1.5
    scene.render.dither_intensity=1.
    scene.view_settings.view_transform="Standard"
    scene.view_settings.look="Medium High Contrast"
    scene.world=bpy.data.worlds.new("Warm studio")
    scene.world.use_nodes=True
    world=scene.world.node_tree.nodes.get("Background")
    world.inputs["Color"].default_value=(1.,.95,.9,1.)
    world.inputs["Strength"].default_value=.43
    cam=bpy.data.cameras.new("Camera")
    cam.type="ORTHO";cam.ortho_scale=studio["canvas"]["camera_scale"]
    camera=bpy.data.objects.new("Camera",cam)
    scene.collection.objects.link(camera);camera.location=(0,0,8);scene.camera=camera
    for name,loc,rotation,energy,size in (
        ("Broad light from upper left",(-3.5,4.3,5.),(.8369788527488708,-5.595438068439762e-08,-2.4584014415740967),535.,3.6),
        ("Very faint neutral fill",(2.5,-2.8,4.5),(.6952186822891235,-5.306312189645723e-08,.728854775428772),70.,3.4),
    ):
        light=bpy.data.lights.new(name,"AREA");light.energy=energy;light.shape="DISK";light.size=size
        ob=bpy.data.objects.new(name,light);scene.collection.objects.link(ob)
        ob.location=loc;ob.rotation_euler=rotation
    ANG=N=512
    PER_RAY=PER=127
    INNER=12
    OUTER=112
    GROUP_NAME="KnitTube | Live Shape Controls V12"
    MOD_NAME="KnitTube | Shape Sliders V12"
    INNER_WALL_STEPS=12;INNER_ARC_STEPS=28;CENTER_STEPS=40;OUTER_ARC_STEPS=32;OUTER_WALL_STEPS=14
    Z_INNER_LIP=.13;Z_CAP=.62;Z_OUTER_LIP=.15;Z_BOTTOM_IN=-.31;Z_BOTTOM_OUT=-.30
    R_IN_SHOULDER=.135;R_OUT_SHOULDER=.205;CROWN=.025
    inner,outer=tube_boundaries(recipe["outline"],ANG)
    old_inner=[Vector(v) for v in inner]
    old_outer=[Vector(v) for v in outer]
    vertices=[]
    section_sample=[]
    for i in range(ANG):
        inner=old_inner[i]
        outer=Vector(old_outer[i])
        # The radial direction is from inner boundary through the original ray.
        vec=outer-Vector((inner.x,inner.y))
        L=vec.length
        if L < R_IN_SHOULDER+R_OUT_SHOULDER+0.08:
            raise RuntimeError(f"Insufficient width at ray {i}: {L:.3f}")
        direction=vec/L
        rows=[]
        def pt(r,z):
            return (inner.x+direction.x*r,inner.y+direction.y*r,z)

        # Bottom of the inner bore. The small undercut ends at the bore lip
        # with vertical tangent (same tangent as the inner shoulder arc).
        for j in range(INNER_WALL_STEPS+1):
            t=j/INNER_WALL_STEPS
            radius= -0.010*(1-t)**2
            z=Z_BOTTOM_IN+(Z_INNER_LIP-Z_BOTTOM_IN)*t
            rows.append(pt(radius,z))
        # A quarter ellipse starts vertically at the cutout and becomes
        # horizontal at the top. Equal angles give smooth density near lip.
        for j in range(1,INNER_ARC_STEPS+1):
            theta2=(math.pi/2)*(j/INNER_ARC_STEPS)
            radius=R_IN_SHOULDER*(1-math.cos(theta2))
            z=Z_INNER_LIP+(Z_CAP-Z_INNER_LIP)*math.sin(theta2)
            rows.append(pt(radius,z))
        # Slight continuous crown; zero first derivative at both ends.
        inner_top=R_IN_SHOULDER
        outer_top=L-R_OUT_SHOULDER
        for j in range(1,CENTER_STEPS+1):
            t=j/CENTER_STEPS
            radius=inner_top+(outer_top-inner_top)*t
            z=Z_CAP+CROWN*math.sin(math.pi*t)**2
            rows.append(pt(radius,z))
        # Outer rounding: top starts horizontally and rolls into vertical.
        for j in range(1,OUTER_ARC_STEPS+1):
            theta2=(math.pi/2)*(j/OUTER_ARC_STEPS)
            radius=L-R_OUT_SHOULDER+R_OUT_SHOULDER*math.sin(theta2)
            z=Z_OUTER_LIP+(Z_CAP-Z_OUTER_LIP)*math.cos(theta2)
            rows.append(pt(radius,z))
        # Physical sidewall, tangent to the shoulder at the lip.
        for j in range(1,OUTER_WALL_STEPS+1):
            t=j/OUTER_WALL_STEPS
            radius=L-0.010*(1-math.cos(math.pi*t/2))
            z=Z_OUTER_LIP+(Z_BOTTOM_OUT-Z_OUTER_LIP)*t
            rows.append(pt(radius,z))
        assert len(rows)==PER_RAY
        vertices.extend(rows)
        if i in [0,64,128,192,256,320,384,448]:
            section_sample.append({
                "ray":i,"length":round(L,3),
                "hole_lip":tuple(round(v,3) for v in rows[INNER_WALL_STEPS]),
                "inner_top":tuple(round(v,3) for v in rows[INNER_WALL_STEPS+INNER_ARC_STEPS]),
                "outer_top":tuple(round(v,3) for v in rows[INNER_WALL_STEPS+INNER_ARC_STEPS+CENTER_STEPS]),
                "outer_lip":tuple(round(v,3) for v in rows[INNER_WALL_STEPS+INNER_ARC_STEPS+CENTER_STEPS+OUTER_ARC_STEPS])
            })

    faces=[]
    for i in range(ANG):
        ni=(i+1)%ANG
        for j in range(PER_RAY):
            nj=(j+1)%PER_RAY
            faces.append((i*PER_RAY+j,ni*PER_RAY+j,
                          ni*PER_RAY+nj,i*PER_RAY+nj))

    mesh=bpy.data.meshes.new("C1 continuous sectional surfaces / V10")
    mesh.from_pydata(vertices,[],faces)
    mesh.update()
    uvname="Planar V-stitch UV"
    uv=mesh.uv_layers.new(name=uvname)
    for poly in mesh.polygons:
        for loop_index in poly.loop_indices:
            v=mesh.vertices[mesh.loops[loop_index].vertex_index].co
            uv.data[loop_index].uv=((v.x+2)/4,(v.y+2)/4)

    bm=bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(bm,faces=bm.faces)
    assert all(e.is_manifold for e in bm.edges)
    assert all(f.calc_area()>1e-12 for f in bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    for polygon in mesh.polygons: polygon.use_smooth=True

    obj=bpy.data.objects.new("Stuffed patch with steep triangular cutout",mesh)
    scene.collection.objects.link(obj)
    obj.location=(0,0,-.1538519561290741)
    obj.scale=(1,1,.6891505122184753)
    def smooth(t):
        t=max(0.,min(1.,t))
        return t*t*(3-2*t)
    def bell(j, a, b):
        if j<a or j>b: return 0.
        return math.sin(math.pi*(j-a)/(b-a))**2
    def superellipse(th,p,sx,sy,c):
        ct,st=math.cos(th),math.sin(th)
        r=((abs(ct)/sx)**p+(abs(st)/sy)**p)**(-1/p)
        return Vector((c.x+r*ct,c.y+r*st))

    ring_outer=[mesh.vertices[i*PER+OUTER].co.copy() for i in range(N)]
    ring_inner=[mesh.vertices[i*PER+INNER].co.copy() for i in range(N)]
    oc=sum((Vector((p.x,p.y)) for p in ring_outer),Vector((0,0)))/N
    ic=sum((Vector((p.x,p.y)) for p in ring_inner),Vector((0,0)))/N
    sx=(max(p.x for p in ring_outer)-min(p.x for p in ring_outer))/2
    sy=(max(p.y for p in ring_outer)-min(p.y for p in ring_outer))/2
    assert math.isclose(sx, recipe["outline"]["outer"]["a"], abs_tol=1e-6)
    assert math.isclose(sy, recipe["outline"]["outer"]["b"], abs_tol=1e-6)

    # Arc-length neighborhood blur of the hole contour. Rescale smoothed
    # coordinates to retain the original horizontal and vertical envelopes.
    weights=[math.exp(-0.5*(k/10.)**2) for k in range(-25,26)]
    wsum=sum(weights)
    hole_sm=[]
    for i in range(N):
        q=Vector((0.,0.))
        for k,w in zip(range(-25,26),weights):
            v=ring_inner[(i+k)%N]
            q+=w*Vector((v.x,v.y))
        hole_sm.append(q/wsum)
    smxc=sum(p.x for p in hole_sm)/N
    smyc=sum(p.y for p in hole_sm)/N
    w0=max(p.x for p in ring_inner)-min(p.x for p in ring_inner)
    h0=max(p.y for p in ring_inner)-min(p.y for p in ring_inner)
    w1=max(p.x for p in hole_sm)-min(p.x for p in hole_sm)
    h1=max(p.y for p in hole_sm)-min(p.y for p in hole_sm)
    round_delta=[]
    for i in range(N):
        p=ring_inner[i]
        s=hole_sm[i]
        new=Vector((ic.x+(s.x-smxc)*w0/w1,ic.y+(s.y-smyc)*h0/h1))
        round_delta.append(new-Vector((p.x,p.y)))

    controls=[
        ("Triangle Height","kp_triangle_height",0.38,0.,1.,"Make the hole taller in Y, leaving its X width unchanged.","Inner"),
        ("Outer Roundness X","kp_round_x",0.62,0.,1.,"Round left/right corners toward an old CRT screen.","Outer"),
        ("Outer Roundness Y","kp_round_y",0.58,0.,1.,"Round top/bottom corners toward an old CRT screen.","Outer"),
        ("Outer Shoulder Roll X","kp_roll_x",0.22,-1.,1.,"Adjust shoulder curvature near left/right sides.","Curvature"),
        ("Outer Shoulder Roll Y","kp_roll_y",0.18,-1.,1.,"Adjust shoulder curvature near top/bottom sides.","Curvature"),
        ("Top Smoothness","kp_top_smooth",0.32,-1.,1.,"Blend top profile toward a wider Gaussian-smoothed height transition.","Curvature"),
        ("Inner Roundness","kp_inner_round",0.18,0.,1.,"Round triangle corners with a smooth cyclic hole contour, preserving extents.","Inner"),
        ("Inner Shoulder Roll","kp_inner_roll",0.28,-1.,1.,"Adjust the curve between hole wall and top surface.","Inner")
    ]
    for _,attr,*_ in controls:
        assert not mesh.attributes.get(attr),attr
        mesh.attributes.new(name=attr,type="FLOAT_VECTOR",domain="POINT")

    # Smooth radial Z with a wide Gaussian; the offset is masked to keep seam
    # positions unchanged. Unlike a simple sinusoidal Z lift this directly
    # changes slope/curvature and retains the manual overall height.
    kw=[math.exp(-0.5*(k/9.0)**2) for k in range(-23,24)]
    kwtotal=sum(kw)
    for i in range(N):
        outer=ring_outer[i]
        theta=math.atan2(outer.y-oc.y,outer.x-oc.x)
        desired=superellipse(theta,2.45,sx,sy,oc)
        dxy=desired-Vector((outer.x,outer.y))
        xdir=math.cos(theta)**2
        ydir=math.sin(theta)**2
        zrow=[mesh.vertices[i*PER+j].co.z for j in range(PER)]
        for j in range(PER):
            ix=i*PER+j
            v=mesh.vertices[ix].co
            hmask=1.0-smooth((j-24)/66)
            omask=smooth((j-50)/(OUTER-50))
            imask=1.0-smooth((j-16)/54)
            dz_top=(sum(w*zrow[max(0,min(PER-1,j+k))] for k,w in zip(range(-23,24),kw))/kwtotal-zrow[j])*bell(j,17,111)*2.6
            delta=[
                (0.,(v.y-ic.y)*0.48*hmask,0.),
                (dxy.x*omask*xdir,dxy.y*omask*xdir,0.),
                (dxy.x*omask*ydir,dxy.y*omask*ydir,0.),
                (0.,0.,-0.10*xdir*bell(j,80,112)),
                (0.,0.,-0.10*ydir*bell(j,80,112)),
                (0.,0.,dz_top),
                (round_delta[i].x*imask,round_delta[i].y*imask,0.),
                (0.,0.,-0.085*bell(j,12,40)),
            ]
            for (_,attr,*_),d in zip(controls,delta):
                mesh.attributes[attr].data[ix].vector=d

    group=bpy.data.node_groups.new(GROUP_NAME,"GeometryNodeTree")
    group.is_modifier=True
    group.interface.new_socket(name="Geometry",in_out="INPUT",socket_type="NodeSocketGeometry")
    group.interface.new_socket(name="Geometry",in_out="OUTPUT",socket_type="NodeSocketGeometry")
    panels={name:group.interface.new_panel(name=name) for name in ("Outer","Curvature","Inner")}
    sockets={}
    for label,attr,default,minimum,maximum,description,panel in controls:
        sk=group.interface.new_socket(name=label,in_out="INPUT",socket_type="NodeSocketFloat",parent=panels[panel])
        sk.default_value=default
        sk.min_value=minimum
        sk.max_value=maximum
        sk.description=description
        sockets[label]=sk
    nodes=group.nodes
    links=group.links
    inputnode=nodes.new("NodeGroupInput")
    inputnode.location=(-800,300)
    outputnode=nodes.new("NodeGroupOutput")
    outputnode.location=(650,250)
    sumout=None
    for idx,(label,attr,*_) in enumerate(controls):
        attrnode=nodes.new("GeometryNodeInputNamedAttribute")
        attrnode.data_type="FLOAT_VECTOR"
        attrnode.inputs["Name"].default_value=attr
        attrnode.location=(-810,-idx*180)
        scaler=nodes.new("ShaderNodeVectorMath")
        scaler.operation="SCALE"
        scaler.label=label
        scaler.location=(-540,-idx*180)
        links.new(attrnode.outputs["Attribute"],scaler.inputs[0])
        links.new(inputnode.outputs[label],scaler.inputs["Scale"])
        if sumout is None:
            sumout=scaler.outputs["Vector"]
        else:
            add=nodes.new("ShaderNodeVectorMath")
            add.operation="ADD"
            add.location=(-220+idx*95,110-idx*100)
            links.new(sumout,add.inputs[0])
            links.new(scaler.outputs["Vector"],add.inputs[1])
            sumout=add.outputs["Vector"]
    setpos=nodes.new("GeometryNodeSetPosition")
    setpos.location=(450,250)
    links.new(inputnode.outputs["Geometry"],setpos.inputs["Geometry"])
    links.new(sumout,setpos.inputs["Offset"])
    links.new(setpos.outputs["Geometry"],outputnode.inputs["Geometry"])
    mod=obj.modifiers.new(MOD_NAME,"NODES")
    mod.node_group=group
    mod.show_render=True
    mod.show_viewport=True
    mod.show_in_editmode=True
    for label,_,default,*_ in controls:
        getattr(mod.properties.inputs,sockets[label].identifier).value=recipe['sliders'][label]

    mat=bpy.data.materials.new("Poly Haven Knitted Fleece - B")
    mat.use_nodes=True
    obj.data.materials.append(mat)
    bsdf=mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value=(.6,.001,.003,1)
    bsdf.inputs["Roughness"].default_value=.88
    bsdf.inputs["Subsurface Scale"].default_value=.005
    variant="B"
    normal_strength=studio["material"]["normal_strength"]
    disp_strength=studio["material"]["displacement"]
    nodes=mat.node_tree.nodes
    links=mat.node_tree.links
    bsdf=next(n for n in nodes if n.type=="BSDF_PRINCIPLED")
    out=next(n for n in nodes if n.type=="OUTPUT_MATERIAL")
    base=tuple(bsdf.inputs["Base Color"].default_value)
    rough=bsdf.inputs["Roughness"].default_value
    for key in ("Normal","Roughness","Base Color"):
        for link in list(bsdf.inputs[key].links): links.remove(link)
    # Keep original red and other shader properties, remove disconnected legacy nodes.
    for n in list(nodes):
        if n not in (bsdf,out): nodes.remove(n)
    bsdf.inputs["Base Color"].default_value=base
    bsdf.location=(600,180)
    out.location=(920,180)
    def smooth(x):
        t=max(0.,min(1.,x));return t*t*(3-2*t)
    mask=mesh.attributes.new(name="kp_fabric_mask",type="FLOAT",domain="POINT")
    vg=obj.vertex_groups.new(name="Knit exterior only")
    # Exclude bore (rings 0..12) and underside. Fade through the shoulder.
    for j in range(127):
        w=smooth((j-12)/15)*smooth((126-j)/10)
        ids=[i*127+j for i in range(512)]
        for idx in ids:mask.data[idx].value=w
        if w>0:vg.add(ids,w,"REPLACE")
    uv=mesh.uv_layers.new(name="Poly Haven planar knit")
    for loop in mesh.loops:
        v=mesh.vertices[loop.vertex_index].co
        uv.data[loop.index].uv=(.5+v.x*studio['material']['uv_per_unit'],.5+v.y*studio['material']['uv_per_unit'])
    mesh.uv_layers.active=uv
    uvnode=nodes.new("ShaderNodeUVMap");uvnode.uv_map=uv.name;uvnode.location=(-1000,300)
    def image_node(suffix,name,y):
        path=assets/("knitted_fleece_"+suffix+"_2k.png")
        im=bpy.data.images.load(str(path),check_existing=True)
        im.colorspace_settings.name="Non-Color"
        n=nodes.new("ShaderNodeTexImage");n.image=im;n.label=name;n.location=(-760,y);n.extension="REPEAT"
        links.new(uvnode.outputs["UV"],n.inputs["Vector"])
        return n
    height=image_node("disp","Poly Haven Height (geometry displacement)",-520)
    normal=image_node("nor_gl","Poly Haven OpenGL Normal",300)
    rtex=image_node("rough","Poly Haven Roughness",-100)
    attr=nodes.new("ShaderNodeAttribute");attr.attribute_name=mask.name;attr.label="Exterior mask";attr.location=(-760,-850)
    mul=nodes.new("ShaderNodeMath");mul.operation="MULTIPLY";mul.inputs[1].default_value=normal_strength;mul.location=(-360,250)
    links.new(attr.outputs["Fac"],mul.inputs[0])
    norm=nodes.new("ShaderNodeNormalMap");norm.uv_map=uv.name;norm.location=(-100,300)
    links.new(normal.outputs["Color"],norm.inputs["Color"]);links.new(mul.outputs[0],norm.inputs["Strength"]);links.new(norm.outputs["Normal"],bsdf.inputs["Normal"])
    rm=nodes.new("ShaderNodeMapRange");rm.location=(-350,-100)
    rm.inputs["To Min"].default_value=.60 if variant=="A" else .48
    rm.inputs["To Max"].default_value=.90
    links.new(rtex.outputs["Color"],rm.inputs["Value"])
    mix=nodes.new("ShaderNodeMixRGB");mix.location=(0,-100);mix.inputs[1].default_value=(rough,rough,rough,1)
    links.new(attr.outputs["Fac"],mix.inputs[0]);links.new(rm.outputs["Result"],mix.inputs[2]);links.new(mix.outputs[0],bsdf.inputs["Roughness"])
    # Real displacement after the user's live Geometry Nodes. Simple subdivision
    # preserves the saved macro surface, instead of applying a smoothing modifier.
    sub=obj.modifiers.new("Knit sampling resolution","SUBSURF");sub.subdivision_type="SIMPLE";sub.levels=1;sub.render_levels=2
    tex=bpy.data.textures.new("Poly Haven height - "+variant,type="IMAGE");tex.image=height.image
    d=obj.modifiers.new("Knit height - "+variant,"DISPLACE");d.texture=tex;d.texture_coords="UV";d.uv_layer=uv.name;d.direction="NORMAL";d.vertex_group=vg.name;d.mid_level=.5;d.strength=disp_strength
    return scene,obj
