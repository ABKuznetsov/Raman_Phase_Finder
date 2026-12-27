"""Orthographic Raman voxel view and independent oblique section controls."""
from array import array
from dataclasses import replace
import json
from math import dist
from vibrational_finder.services.volume_section import peak_channels, channel_values, mix_rgb
from vibrational_finder.services.volume_section import volume_mean
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.learning import demo_mode
from vibrational_finder.interface_model.map_view import ACCENT, _COLORS, draw_spectrum, trace_rect, plot_line
from vibrational_finder.services.project_maps import _unpack, intensity_image
from vibrational_finder.services.volume_section import basis, bounds, dot, edges, plane, weights

HELP = "Drag the scan to rotate it, the plane to tilt it, or the square to slide it. Click peaks for RGB."
TITLE = "3D section"
CREATE = "Create 2D map"


class VolumeScene:
    def __init__(self, layer, assignments=(), style=None,heatmap=None,selection=None):
        self.phase_data = self.field = getattr(heatmap,"field",None)
        self.recipe = getattr(heatmap,"recipe",())
        self.selection = selection
        self.roi = self.pending_roi = self.drag_box = self.project = None
        self.source = layer
        self.show_mean = selection is None
        self.style = style
        self.assignments = assignments
        refs = [r for _,_,_,_,results in assignments for r in results]
        self.data = d = layer.data
        self.band = layer.band
        self.box = bounds(d)
        self.middle = tuple((a+b)/2 for a,b in self.box)
        self.camera = [-32, 63]
        self.render_key = None
        self.outline,self.handle,self.preview_rect = [],None,None
        self.drag = None
        rows, cols, _ = d.shape
        nz = len(d.depths)
        if min(rows, cols, nz) < 2:
            raise ValueError("A volume requires at least two points per spatial axis.")
        self.values = array("d")
        for k in range(nz):
            raw = layer.pixels() if k == d.plane else intensity_image(d, layer.band, plane=k)
            self.values.extend(_unpack(raw, "d"))
        self.low, self.high = min(self.values), max(self.values)
        self.mean = volume_mean(d)
        indices = peak_channels(d.axis,self.mean)
        if selection:
            indices = list(dict.fromkeys(indices+peak_channels(d.axis,selection)))
        channel = d.channels(layer.band)
        if channel.stop-channel.start==1 and channel.start not in indices:
            indices.insert(0,channel.start)
        indices = indices[:max(3,(8<<20)//len(self.values))]
        self.vectors = channel_values(d,indices)
        self.options = [tr("Off")]
        self.lines = [(-1,0,0,"")]
        for i,values in self.vectors.items():
            names = sorted({r.candidate.name or r.candidate.entry_id for r in refs
                            if any(abs(b.position+r.score.x_shift-d.axis[i]) <= 4 for b in r.reference_bands)})
            label = " / ".join(names)[:1024] or tr("Unassigned")
            self.lines.append((i,0.,max(0.,max(values)),label))
            self.options.append(f"{d.axis[i]:.6g} cm⁻¹ · {label}")
        self.markers = ()
        self.hit = None
        self.plane_visible = True
        self.slice_view = False
        self.trace_cache = None
        dx, dy = d.pitch or (1, 1)
        z = d.depths if d.pitch else range(nz)
        self.cloud = []
        # Uniform subsampling is confined to the interactive point cloud.
        stride = 1
        while ((cols-1)//stride+1)*((rows-1)//stride+1)*((nz-1)//stride+1) > 2600:
            stride += 1
        for k in range(0, nz, stride):
            for j in range(0, rows, stride):
                for i in range(0, cols, stride):
                    self.cloud.append(((i*dx, j*dy, z[k]), (k*rows+j)*cols+i))
        self.controls = None
        if not self.field and len(self.lines)>=4 and channel.stop-channel.start>1 and demo_mode():
            self.choose([1,2,3])
        self.set_plane(0, 0, 200*(z[d.plane]-self.middle[2])/(z[-1]-z[0]))

    def choose(self, indices):
        self.field = None
        self.render_key = None
        self.markers = tuple(self.lines[i] for i in indices) if any(indices) else ()
        self.texture = None

    def color(self, value):
        span = self.high-self.low
        return _COLORS[min(255, max(0, round(255*(value-self.low)/span))) if span else 128]

    def set_plane(self, a, t, p):
        if self.controls == (a,t,p):
            return
        if self.controls is not None:
            self.selection = self.roi = self.trace_cache = None
            self.show_mean = True
        self.controls = a,t,p
        self.section = plane(self.data, a, t, p/100)
        self.texture = None

    def peak_at(self,x,y):
        if not self.hit:
            return None
        mid,top,bottom,peaks = self.hit
        if x<mid or not top<=y<=bottom or not peaks:
            return None
        idx = min(peaks,key=lambda i:abs(peaks[i][0]-x))
        return idx if abs(peaks[idx][0]-x)<=12 else None

    def toggle_plane(self):
        if not self.slice_view:
            self.drag = None
            self.plane_visible = not self.plane_visible

    def toggle_slice(self):
        self.drag = None
        if self.section or self.slice_view:
            self.slice_view = not self.slice_view

    def switch_trace(self):
        self.show_mean = not self.show_mean
        self.trace_cache = None

    def toggle_phases(self):
        show = not self.field
        self.choose([0,0,0])
        if show:
            self.field = self.phase_data

    def actions(self,x,y):
        actions = []
        if self.hit and x>=self.hit[0]:
            idx = self.peak_at(x,y)
            if idx:
                for j,color in enumerate(("Red","Green","Blue")):
                    def assign(j=j):
                        chosen = [self.lines.index(m) if m!=self.lines[idx] else 0 for m in self.markers] or [0]*3
                        chosen[j] = idx
                        self.choose(chosen)
                    actions.append((tr(color)+" · "+self.options[idx],assign))
            if self.markers:
                actions.append((tr("Clear RGB"),lambda:self.choose([0,0,0])))
            if self.selection:
                actions.append((tr("Selected spectrum" if self.show_mean else "Mean spectrum of the whole volume"),self.switch_trace))
            actions.append((tr("Add XYZ mean"),"mean"))
            actions.append((tr("Identify phases in XYZ mean"),"identify"))
        else:
            if self.phase_data:
                actions.append((tr("Heatmap" if self.field else "By phase"),self.toggle_phases))
            if self.section or self.slice_view:
                actions.append(("3D" if self.slice_view else tr("Scan section"),self.toggle_slice))
            if not self.plane_visible:
                return actions
            for name,a,t in (("XY",0,0),("XZ",0,90),("YZ",90,90)):
                actions.append((name,lambda a=a,t=t:self.set_plane(a,t,0)))
            if self.section:
                actions.append((tr(CREATE),"section"))
        return actions

    def press(self, x, y, shift=False):
        if self.hit and x >= self.hit[0]:
            i = self.peak_at(x,y)
            if not i:
                return
            chosen = [self.lines.index(m) for m in self.markers] if self.markers else [0]*3
            if i in chosen:
                chosen[chosen.index(i)] = 0
            else:
                chosen[chosen.index(0) if 0 in chosen else 2] = i
            self.choose(chosen)
            return
        if self.slice_view and self.preview_rect:
            x0,y0,x1,y1 = self.preview_rect
            if x0<=x<x1 and y0<=y<y1:
                self.drag = x,y,"roi",tuple(self.camera),self.controls
            return
        if not self.plane_visible:
            mode = "camera"
        elif self.handle and dist(self.handle,(x,y)) <= 11:
            mode = "slide"
        elif shift or on_plane(self.outline,x,y) or (self.preview_rect and
                self.preview_rect[0]<=x<=self.preview_rect[2] and self.preview_rect[1]<=y<=self.preview_rect[3]):
            mode = "plane"
        else:
            mode = "camera"
        self.drag = x, y, mode, tuple(self.camera), self.controls

    def move(self, x, y):
        if not self.drag:
            return
        x0,y0,mode,(az,el),(a,t,p) = self.drag
        dx,dy = x-x0,y-y0
        if mode=="roi":
            self.drag_box = self.rect(x0,y0,x,y)
        elif mode=="slide":
            self.set_plane(a,t,max(-99,min(99,p-dy*.65)))
        elif mode=="plane":
            if not (dx or dy):
                self.set_plane(a,t,p)
                return
            from math import radians, atan2, degrees, acos, sin, cos, hypot
            right,up,normal = basis(az,el)
            axis = tuple((dy*r+dx*u)/hypot(dx,dy) for r,u in zip(right,up))
            angle = radians(.55*hypot(dx,dy))
            start = basis(a,t)[2]
            cross = tuple(axis[i-2]*start[i-1]-axis[i-1]*start[i-2] for i in range(3))
            rx,ry,rz = (c*cos(angle)+k*sin(angle)+b*dot(axis,start)*(1-cos(angle))
                        for c,k,b in zip(start,cross,axis))
            self.set_plane(degrees(atan2(rx,-ry)),degrees(acos(max(-1,min(1,rz)))),max(-99,min(99,p)))
        else:
            self.camera = [az-.55*dx,el+.55*dy]

    def release(self, x, y):
        if not self.drag:
            return
        a,b,mode,*_ = self.drag
        if mode=="roi":
            self.pending_roi = self.rect(a,b,x,y)
            self.drag_box = None
        elif mode=="plane" and dist((a,b),(x,y))<3 and self.project and self.section:
            # Invert the projected section basis to locate the sampled cell.
            sec = self.section
            ox,oy = self.project(sec.origin)
            ux,uy = self.project(sec.point(1,0))
            vx,vy = self.project(sec.point(0,1))
            ux,uy,vx,vy = ux-ox,uy-oy,vx-ox,vy-oy
            det = ux*vy-uy*vx
            if abs(det)>1.e-8:
                i = round(((x-ox)*vy-(y-oy)*vx)/det)
                j = round(((y-oy)*ux-(x-ox)*uy)/det)
                if 0<=i<sec.width and 0<=j<sec.height and weights(self.data,sec.point(i,j)):
                    self.pending_roi = (i,j,i+1,j+1)
        else:
            self.move(x,y)
        self.drag = None

    def rect(self,x,y,r,b):
        from .map_view import MapRect,drag_box
        l,t,right,bottom = self.preview_rect
        area = MapRect(l,t,right-l,bottom-t,self.section.width,self.section.height)
        return drag_box(area.cell(x,y,True),area.cell(r,b,True))

    def selection_task(self,frame,box):
        from vibrational_finder.services.volume_section import extract
        from vibrational_finder.services.project_maps import mean_spectrum
        x,y,r,b = box
        section = self.section
        part = replace(section,origin=section.point(x,y),width=r-x,height=b-y)
        info = json.dumps([self.controls,box])
        def calculate():
            layer = extract(frame.layer,part,"ROI")
            values = mean_spectrum(layer.data,layer.box)
            return replace(frame,spectrum=values,section_info=info,whole_volume=False)
        return calculate

    def selected_frame(self,frame):
        if self.show_mean:
            return replace(frame,volume=None,spectrum=self.mean,whole_volume=True,section_info="")
        return replace(frame,volume=None,spectrum=self.selection,whole_volume=False,
                       section_info=json.dumps([self.controls,self.roi]) if self.roi else "")

    def scroll(self, delta):
        if not self.slice_view and not self.plane_visible:
            return
        a,t,p = self.controls
        self.set_plane(a,t,max(-99,min(99,p+(2 if delta>0 else -2))))

    def sample(self):
        s = self.section
        rows, cols, _ = self.data.shape
        w, h = min(96,s.width), min(96,s.height)
        pixels = []
        for j in range(h):
            for i in range(w):
                xyz = s.point(i*(s.width-1)/(w-1), j*(s.height-1)/(h-1))
                group = weights(self.data, xyz)
                value = sum(f*self.values[(k*rows+y)*cols+x] for x,y,k,f in group)
                if group and self.field:
                    channels,scale = self.field
                    from vibrational_finder.services.phase_map import phase_color
                    pixels.append(phase_color(tuple(sum(f*c[(k*rows+y)*cols+x] for x,y,k,f in group)
                                                    for c in channels),scale))
                elif group and self.markers:
                    def sample(i):
                        return sum(f*self.vectors[i][(k*rows+y)*cols+x] for x,y,k,f in group)
                    pixels.append(mix_rgb(self.markers,sample))
                else:
                    pixels.append(self.color(value) if group else b"\xff"*3)
        return w,h,pixels

    def raster(self, w,h):
        if not self.texture:
            self.texture = self.sample()
        nx, ny, pixels = self.texture
        xs = [int((x+.5)*nx/w) for x in range(w)]
        lines = [b"".join(pixels[y*nx+x] for x in xs) for y in range(ny)]
        return b"".join(lines[int((y+.5)*ny/h)] for y in range(h))

    def draw(self, canvas, width, height):
        if width < 300 or height < 210:
            return
        self.spectrum(canvas,width,height)
        mid = int(width*.48)
        side = min(mid-52,height-88)
        scale = side/dist(*zip(*self.box))
        u,v,n = basis(*self.camera)

        def project(point):
            r = tuple(a-b for a,b in zip(point,self.middle))
            return mid/2+scale*dot(r,u), height/2-10-scale*dot(r,v)

        self.project = project
        self.outline,self.handle,self.preview_rect = [],None,None
        if self.slice_view and self.section:
            self.draw_slice(canvas,mid,height,side)
            return
        low, high = self.band
        label = f"{low:.7g}" if low == high else f"{low:.7g}–{high:.7g}"
        canvas.text(mid/2,18, tr("Phase contrast") if self.field else "3D   ·   RGB" if self.markers else f"3D   ·   {label} cm⁻¹")
        key = tuple(self.camera),self.markers,side,bool(self.drag),self.controls if self.plane_visible else None
        if self.render_key != key:
            try:
                self.rendered = render_volume(self,side)
            except ImportError:
                self.rendered = None
            self.render_key = key
        if self.rendered:
            canvas.image(round((mid-side)/2), (height-side)//2-10,side,side,self.rendered)
        for a,b in edges(self.box):
            canvas.line([project(a),project(b)], "#a7b5c1",1)
        if not self.rendered:
            radius = min(5,max(1,side/85))
            for point,index in sorted(self.cloud,key=lambda pair:dot(pair[0],n)):
                rgb = mix_rgb(self.markers,lambda i:self.vectors[i][index]) if self.markers else self.color(self.values[index])
                if self.field:
                    from vibrational_finder.services.phase_map import phase_pixel
                    rgb = phase_pixel(self.field,index)
                color = "#"+rgb.hex()
                x,y = project(point)
                canvas.box(x-radius,y-radius,x+radius,y+radius,color,0)
        for i,axis in enumerate("XYZ"):
            tip = tuple(pair[int(i==j)] for j,pair in enumerate(self.box))
            x,y = project(tip)
            canvas.text(x+(-12 if x<mid/2 else 12),y,axis)
        if self.plane_visible:
            self.draw_plane(canvas, project, mid, height)
        self.legend(canvas,mid,height)
        from vibrational_finder.interface_model.map_view import phase_labels
        labels = []
        global_names = list(dict.fromkeys(row[3] for row in self.assignments if row[2] is None))
        if global_names:
            canvas.text(mid/2,37,"XYZ · "+" / ".join(global_names)[:max(16,mid//9-7)])
        for _,_,xyz,names,_ in self.assignments:
            if xyz is not None:
                x,y = project(xyz)
                canvas.box(x-3,y-3,x+3,y+3,"#006b80",0)
                labels.append((x,y,names))
        phase_labels(canvas,labels,mid,height)

    def draw_plane(self, canvas, project, mid, height):
        s = self.section
        if not s:
            canvas.text(mid/2,height-25,tr("Move the plane inside the scan."))
            return
        points = list(map(project,s.polygon))
        if self.roi and not self.show_mean:
            x,y,r,b = self.roi
            px,py = project(s.point((x+r-1)/2,(y+b-1)/2))
            canvas.box(px-5,py-5,px+5,py+5,"#ffffff",3)
            canvas.box(px-4,py-4,px+4,py+4,"#121a27",2)
        self.outline = points
        self.handle = min(points,key=lambda p:p[1])
        for color,stroke in (("#ffffff",5),(ACCENT,2.5)):
            canvas.line(points+[points[0]],color,stroke)
        hx,hy = self.handle
        canvas.box(hx-6,hy-6,hx+6,hy+6,ACCENT,0)
        canvas.box(hx-4,hy-4,hx+4,hy+4,"#ffffff",1)
        unit = "µm" if self.data.pitch else "px"
        canvas.text(mid/2,height-61,f"Δ = {s.offset:.4g} {unit}")

    def draw_slice(self,canvas,mid,height,side):
        s = self.section
        cx = mid//2
        canvas.text(cx,18,tr("Scan section")+f"   ·   {s.width} × {s.height} px")
        dx,dy = s.pitch
        ratio = s.width*dx/(s.height*dy)
        w,h = max(1,round(side*min(1,ratio))), max(1,round(side*min(1,1/ratio)))
        l,t = cx-w//2,(height-h)//2-10
        self.preview_rect = l,t,l+w,t+h
        canvas.image(l,t,w,h,self.raster(w,h))
        from .map_view import MapRect, draw_locations
        area = MapRect(l,t,w,h,s.width,s.height)
        draw_locations(canvas, area, self.assignments, mid, height,
                       (s.origin,s.du,s.dv), slice_view=True)
        box = self.drag_box or (self.roi if not self.show_mean else None)
        if box:
            rect = area.outline(box)
            canvas.box(*rect,"#151719",4)
            canvas.box(*rect,"#ffffff",2)
        self.legend(canvas,mid,height)

    def legend(self,canvas,mid,height):
        if self.field:
            from vibrational_finder.interface_model.map_view import phase_legend
            phase_legend(canvas,mid,height,self.recipe)
            return
        if self.markers:
            canvas.text(mid/2,height-19,tr("RGB · local background ±55 cm⁻¹ · 0–max"))
            return
        bar = mid-52
        colors = b"".join(_COLORS[round(x*255/(bar-1)) if self.high!=self.low else 128] for x in range(bar))
        canvas.image(26,height-42,bar,9,colors*9)
        canvas.text(26,height-16,f"{self.low:.5g}","left")
        canvas.text(mid-26,height-16,f"{self.high:.5g}","right")

    def spectrum(self, canvas, width, height):
        axis = self.data.axis
        def line(axis,values,pixels):
            if not self.trace_cache or self.trace_cache[0]!=pixels:
                self.trace_cache = pixels,plot_line(axis,values,pixels)
            return self.trace_cache[1]

        values = self.mean if self.show_mean else self.selection
        lo,hi,base,peak = draw_spectrum(canvas,width,height,axis,values,
            "Mean spectrum of the whole volume" if self.show_mean else "Selected spectrum",
            None if self.markers or self.field else self.band,line,self.style)
        if self.field:
            from vibrational_finder.interface_model.map_view import phase_ticks
            phase_ticks(canvas,width,height,axis,self.recipe,self.style)
        left,right,top,bottom = trace_rect(width,height,self.style)
        peaks = {}
        for j,(i,*_) in enumerate(self.lines[1:],1):
            x = left+(right-left)*(axis[i]-lo)/(hi-lo or 1)
            y = bottom-(bottom-top)*(values[i]-base)/(peak-base)
            peaks[j] = x,y
            canvas.box(x-2,y-2,x+2,y+2,"#687786",0)
        self.hit = int(width*.48),top,bottom,peaks
        for j,(marker,color) in enumerate(zip(self.markers,("#db153e","#00864e","#1458dd"))):
            i = marker[0]
            if i>=0:
                x,y = peaks[self.lines.index(marker)]
                canvas.line([(x,top),(x,bottom)],color,1.5)
                canvas.box(x-4,y-4,x+4,y+4,color,0)
                label_x = left+(right-left)*(j+.5)/3
                canvas.box(label_x-32,30,label_x-24,38,color,0)
                canvas.text(label_x+6,34,f"{axis[i]:.6g}")


NOTE = "Accepted phases of the active spectrum within ±4 cm⁻¹. A line alone does not identify a phase."


def render_volume(scene, size):
    """Composite registered scalar fields along the camera normal, far to near."""
    import numpy as np
    from scipy.ndimage import affine_transform, zoom

    d = scene.data
    nz, ny, nx, _ = d.grid_shape
    shape = nz,ny,nx
    u,v,n = basis(*scene.camera)
    diameter = dist(*zip(*scene.box))
    rotating = scene.drag is not None
    steps = 28 if rotating else 56
    pixels = min(size, 88 if rotating else 184)
    grid = (steps,pixels,pixels)
    transform = np.array([n,tuple(-a for a in v),u]).T[::-1]
    transform *= diameter/(np.array(grid)-1)
    transform *= ((np.array(shape)-1)/np.ptp(scene.box,axis=1)[::-1])[:,None]
    offset = (np.array(shape)-1-transform@(np.array(grid)-1))/2

    def project(values,low,high):
        field = np.asarray(values).reshape(shape)
        if d.pitch and not np.allclose(np.diff(d.depths), d.depths[1]-d.depths[0]):
            from scipy.interpolate import interp1d
            field = interp1d(d.depths,field,axis=0)(np.linspace(*scene.box[2],nz))
        volume = affine_transform(field,transform,offset,output_shape=grid,output=np.float32,
                                  order=1,cval=low)
        return np.clip((volume-low)/(high-low or 1),0,1)

    if scene.field:
        channels,scale = scene.field
        rgb = np.stack([project(c,0.,scale) for c in channels],axis=-1)
        strength = rgb.max(axis=-1)
        rgb /= np.maximum(.01,strength[...,None])
    elif scene.markers:
        rgb = np.zeros((*grid,3),np.float32)
        for j,(idx,lo,hi,_) in enumerate(scene.markers):
            if idx>=0:
                rgb[...,j] = project(scene.vectors[idx],lo,hi)
        strength = rgb.max(axis=-1)
        rgb /= np.maximum(.01,strength[...,None])
    else:
        strength = project(scene.values,scene.low,scene.high)
        palette = np.frombuffer(b"".join(_COLORS),dtype=np.uint8).reshape(-1,3)
        rgb = palette[np.clip(strength*255,0,255).astype(np.uint8)]/np.float32(255)
    # Opacity is display-only. The exported section keeps all measured intensities.
    alpha = 1-np.exp(-np.maximum(0,strength-.33)**1.25*(86/steps))
    dz,dy,dx = np.gradient(strength,1/steps,1/pixels,1/pixels)
    lighting = (.45*dx+.55*dy-.70*dz)/np.sqrt(dx*dx+dy*dy+dz*dz+1.e-6)
    rgb *= (.68+.30*lighting[...,None])
    image = np.ones((pixels,pixels,3),np.float32)
    # Intersect each viewing ray with the calibrated section. Composite the
    # intersection at its true depth, keeping structures in front translucent.
    section = scene.section if scene.plane_visible else None
    normal = basis(*scene.controls[:2])[2]
    cosine = dot(normal,n)
    if section and abs(cosine)>.001:
        xy = np.linspace(-diameter/2,diameter/2,pixels,dtype=np.float32)
        z = (section.offset-dot(normal,u)*xy[None,:]+dot(normal,v)*xy[:,None])/cosine
        valid = np.ones_like(z,dtype=bool)
        for j,(lo,hi) in enumerate(scene.box):
            coordinate = n[j]*z+u[j]*xy[None,:]-v[j]*xy[:,None]
            valid &= np.abs(coordinate)<=(hi-lo)/2+1.e-6
        depth = np.where(valid,np.rint((z/diameter+.5)*(steps-1)),-1)
    else:
        depth = np.full((pixels,pixels),-1)
    for k,(plane_color, opacity) in enumerate(zip(rgb,alpha)):
        image += (plane_color-image)*np.where((depth>=0)&(k>depth),opacity*.32,opacity)[...,None]
        mask = depth==k
        if mask.any():
            blend = np.minimum(1.,strength[k][mask,None]*2.4)
            tint = np.array([.84,.90,.96],np.float32)
            image[mask] = .25*image[mask]+.75*(tint*(1-blend)+blend*plane_color[mask])
    if pixels != size:
        image = zoom(image,(size/pixels,size/pixels,1),order=1)
    return np.clip(image*255,0,255).astype(np.uint8).tobytes()


def on_plane(points, x, y):
    signs = []
    for (a,b),(c,d) in zip(points,points[1:]+points[:1]):
        vx,vy = c-a,d-b
        length = vx*vx+vy*vy
        t = max(0,min(1,((x-a)*vx+(y-b)*vy)/(length or 1)))
        if (a+t*vx-x)**2+(b+t*vy-y)**2<36:
            return True
        signs.append(vx*(y-b)-vy*(x-a))
    return bool(signs) and (min(signs)>=0 or max(signs)<=0)
