"""Calibrated planes through a Raman volume. Coordinates refer to voxel centres."""
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from itertools import product
from math import atan2, ceil, cos, dist, radians, sin, sqrt
from struct import Struct
from uuid import uuid4

from vibrational_finder.cancellation import checkpoint, report_task_progress
from .project_maps import MapData, MapLayer, _check_data, _Scratch, _unpack, _FORMATS, intensity_image


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def at(p, u, x, v, y):
    return tuple(a+b*x+c*y for a, b, c in zip(p, u, v))


def section_pixel(xyz, origin, du, dv):
    """Coordinates of a saved location on a matching section, in pixel centres."""
    delta = tuple(a-b for a,b in zip(xyz, origin))
    x, y = (dot(delta, step)/dot(step, step) for step in (du, dv))
    if dist(at(origin, du, x, dv, y), xyz) <= 1e-5 * min(sqrt(dot(s,s)) for s in (du,dv)):
        return x, y


def basis(azimuth, tilt):
    a, t = radians(azimuth), radians(tilt)
    return ((cos(a), sin(a), 0.), (-sin(a)*cos(t), cos(a)*cos(t), sin(t)),
            (sin(a)*sin(t), -cos(a)*sin(t), cos(t)))


def bounds(data):
    rows, cols, _ = data.shape
    dx, dy = data.pitch or (1., 1.)
    z = data.depths if data.pitch else range(len(data.depths))
    return ((0., (cols-1)*dx), (0., (rows-1)*dy), (z[0], z[-1]))


def edges(box):
    for axis in range(3):
        for a in product(*[pair if i != axis else pair[:1] for i, pair in enumerate(box)]):
            yield a, (*a[:axis], box[axis][1], *a[axis+1:])


@dataclass(frozen=True)
class Section:
    origin: tuple
    du: tuple
    dv: tuple
    width: int
    height: int
    polygon: tuple
    offset: float

    def point(self, x, y):
        return at(self.origin, self.du, x, self.dv, y)

    @property
    def pitch(self):
        return tuple(sqrt(dot(step, step)) for step in (self.du, self.dv))


def plane(data, azimuth, tilt, fraction):
    """Clip to the measured box, then sample the complete polygon on a regular grid."""
    box = bounds(data)
    u, v, n = basis(azimuth, tilt)
    mid = tuple((a+b)/2 for a, b in box)
    offset = fraction * sum(abs(c)*(b-a)/2 for c, (a, b) in zip(n, box))
    center = dot(mid, n) + offset
    vertices = set()
    for a, b in edges(box):
        lo, hi = dot(a, n), dot(b, n)
        if abs(hi-lo) < 1e-12:
            continue
        t = (center-lo)/(hi-lo)
        if -1e-9 <= t <= 1+1e-9:
            vertices.add(tuple(x+t*(y-x) for x, y in zip(a, b)))
    if len(vertices) < 3:
        return None
    xy = [(dot(p, u), dot(p, v)) for p in vertices]
    cx, cy = (sum(vals)/len(xy) for vals in zip(*xy))
    polygon = tuple(sorted(vertices, key=lambda p: atan2(dot(p, v)-cy, dot(p, u)-cx)))
    dx, dy = data.pitch or (1., 1.)
    dz = (box[2][1]-box[2][0])/(len(data.depths)-1)

    def grid(axis, values):
        lo, hi = min(values), max(values)
        # One step in fractional voxel coordinates, including anisotropic scans.
        density = sqrt(sum((a/d)**2 for a, d in zip(axis, (dx, dy, dz))))
        count = max(1, ceil((hi-lo)*density-1e-9))
        step = tuple(c*(hi-lo)/count for c in axis)
        return lo, count+1, step

    (x, width, du), (y, height, dv) = (grid(axis, coords) for axis, coords in zip((u, v), zip(*xy)))
    if min(dist((0,0,0), step) for step in (du, dv)) < 1e-12:
        return None
    origin = at(tuple(c*center for c in n), u, x, v, y)
    return Section(origin, du, dv, width, height, polygon, offset)


def weights(data, point):
    """Trilinear weights, including the exact end planes and irregular Z intervals."""
    rows, cols, _ = data.shape
    dx, dy = data.pitch or (1., 1.)
    x, y, z = point
    depths = data.depths if data.pitch else range(len(data.depths))
    k = max(0, min(len(depths)-2, bisect_right(depths, z)-1))
    fractional = (x/dx, y/dy, k+(z-depths[k])/(depths[k+1]-depths[k]))
    pairs = []
    for value, size in zip(fractional, (cols, rows, len(depths))):
        if not -1e-7 <= value <= size-1+1e-7:
            return ()
        value = min(size-1, max(0., value))
        i = int(value)
        f = value-i
        pairs.append(((i, 1.),) if f < 1e-10 else ((i+1, 1.),) if f > 1-1e-10 else ((i, 1-f), (i+1, f)))
    return [(i, j, k, a*b*c) for (i, a), (j, b), (k, c) in product(*pairs)]


def extract(layer, section, name):
    """Read neighbouring row blocks on demand. Each channel uses the same spatial weights."""
    data = layer.data
    rows, cols, channels = data.shape
    shape = (section.height, section.width, channels)
    step = _check_data(shape, data.dtype)
    code, size = _FORMATS[data.dtype]
    stride = size*channels
    per_row = (cols+data.step-1)//data.step
    pack = Struct(f"<{channels}{code}").pack
    scratch = _Scratch()
    keys, spans = [], []
    try:
        with data.reader() as read:
            @lru_cache(maxsize=max(8, (16 << 20)//(data.step*stride)))
            def block(row, part):
                left = part*data.step
                key = data.keys[row*per_row+part]
                raw = read(key, (row*cols+left)*stride, min(cols-left, data.step)*stride)
                return _unpack(raw, code)

            for y in range(section.height):
                start = end = 0
                for left in range(0, section.width, step):
                    checkpoint()
                    raw = bytearray()
                    for x in range(left, min(section.width, left+step)):
                        neighbours = weights(data, section.point(x, y))
                        if not neighbours:
                            raw.extend(bytes(stride))
                            continue
                        if not end:
                            start = x
                        end = x+1
                        values = array("d", [0.])*channels
                        for i, j, k, weight in neighbours:
                            part, offset = divmod(i, data.step)
                            source = block(k*rows+j, part)
                            for c in range(channels):
                                values[c] += weight*source[offset*channels+c]
                        raw.extend(pack(*values))
                    scratch.file.write(raw)
                    keys.append(sha256(raw).hexdigest())
                spans.append((start, end))
                report_task_progress(y+1, section.height, "Creating 2D section…")
            block.cache_clear()
        scratch.file.flush()
        record = (data.revision, section.origin, section.du, section.dv, tuple(spans))
        result = MapData(uuid4().hex, name, shape, data.dtype, data.axis,
                         section.pitch if data.pitch else None, tuple(keys), scratch, section=record)
        return MapLayer(result, layer.band, result.extent, intensity_image(result, layer.band))
    except BaseException:
        scratch.file.close()
        raise


def peak_channels(axis, mean):
    """Use the application detector when available, local maxima in offline Tk."""
    try:
        from vibrational_finder.band_detection import detect_bands, BandDetectionOptions
        from vibrational_finder.models import ObservedSpectrum, SignalKind
    except ImportError:
        return sorted((i for i in range(1,len(mean)-1) if mean[i-1]<mean[i]>=mean[i+1]),
                      key=mean.__getitem__, reverse=True)[:12]
    trace = ObservedSpectrum(name="XYZ", kind=SignalKind.RAMAN, x=list(axis), y=list(mean))
    bands = detect_bands(trace, BandDetectionOptions(backend="scipy", min_prominence=.003, max_bands=12))
    peaks = sorted(bands, key=lambda b:b.prominence, reverse=True)
    return list(dict.fromkeys(min(range(len(axis)), key=lambda i: abs(axis[i]-b.position)) for b in peaks))


def channel_values(data, indices):
    values = {i:array("d") for i in indices}
    if not values:
        return values
    n = data.shape[-1]
    code = _FORMATS[data.dtype][0]
    # Local linear continuum for marker contrast, with actual (possibly irregular) coordinates.
    axis = data.axis
    anchors = {}
    for i in values:
        left = min(range(n),key=lambda j: abs(axis[j]-axis[i]+55))
        right = min(range(n),key=lambda j: abs(axis[j]-axis[i]-55))
        if axis[left]<axis[i]<axis[right]:
            anchors[i] = left,right,(axis[i]-axis[left])/(axis[right]-axis[left])
    for _, _, _, _, raw in data.all_blocks():
        checkpoint()
        block = _unpack(raw, code)
        for i, dest in values.items():
            if i in anchors:
                a,b,t = anchors[i]
                dest.extend(z-(l*(1-t)+r*t) for z,l,r in zip(block[i::n],block[a::n],block[b::n]))
            else:
                dest.extend(iter(block[i::n]))
    return values


def mix_rgb(markers, sample):
    return bytes(max(0,min(255,round(255*(sample(i)-lo)/(hi-lo)))) if i>=0 and hi>lo else 0
                 for i,lo,hi,_ in markers)

def volume_mean(data):
    from .project_maps import mean_spectrum
    total = array("d",[0.])*len(data.axis)
    for k in range(len(data.depths)):
        for i,value in enumerate(mean_spectrum(data,data.extent,plane=k)):
            total[i] += value/len(data.depths)
    return tuple(total)
