"""Qualitative Raman maps from independent bands of accepted project references."""
from array import array
from dataclasses import dataclass
from math import isfinite
import re
from statistics import median

from vibrational_finder.cancellation import checkpoint
from .project_maps import _unpack, _FORMATS


@dataclass(frozen=True)
class PhaseLineSet:
    name: str
    color: str
    lines: tuple


def phase_recipe(data, results, colors):
    from vibrational_finder.accepted_components_controller import REFERENCE_COLORS

    axis = data.axis
    if len(axis)<5:
        return ()
    step = median(abs(x-y) for x,y in zip(axis,axis[1:]))
    tolerance = max(4.,step)
    positions = {}
    for result in results:
        key = result.candidate.key
        if key in positions:
            continue
        pairs = dict(result.matched_peak_pairs or ())
        peaks = [(pairs.get(i,b.position+result.score.x_shift), b.intensity)
                 for i,b in enumerate(result.reference_bands)]
        positions[key] = [(x,h) for x,h in peaks if isfinite(x) and isfinite(h) and h>0]
    recipe = []
    seen = set()
    for result in results:
        key = result.candidate.key
        if key in seen:
            continue
        seen.add(key)
        others = [x for k,lines in positions.items() if k!=key for x,_ in lines]
        lines = []
        for x,_ in sorted(positions[key],key=lambda p:-p[1]):
            if any(abs(x-other)<=2*tolerance for other in others):
                continue
            if any(abs(axis[i]-x)<=2*tolerance for _,i,_ in lines):
                continue
            span = max(18.,3*step)
            left,i,right = (min(range(len(axis)),key=lambda j:abs(axis[j]-target))
                            for target in (x-span,x,x+span))
            if abs(axis[i]-x)>tolerance or not axis[left]<axis[i]<axis[right]:
                continue
            lines.append((left,i,right))
            if len(lines)==4:
                break
        if len(lines)>=2:
            color = colors.get(key,"")
            if not re.fullmatch("#[0-9a-fA-F]{6}",color):
                color = REFERENCE_COLORS[len(recipe)%len(REFERENCE_COLORS)]
            recipe.append(PhaseLineSet(result.candidate.name or result.candidate.entry_id,color,tuple(lines)))
    return tuple(recipe)


def phase_field(data,recipe):
    """Second strongest local contrast per phase, on one scale across all depth planes."""
    if not recipe:
        return None
    n = len(data.axis)
    specs = [[(a,i,b,(data.axis[i]-data.axis[a])/(data.axis[b]-data.axis[a]))
              for a,i,b in phase.lines] for phase in recipe]
    colors = [bytes.fromhex(item.color[1:]) for item in recipe]
    rgb = [array("d") for _ in range(3)]
    maximum = 0.
    for _,_,_,_,raw in data.all_blocks():
        checkpoint()
        values = _unpack(raw,_FORMATS[data.dtype][0])
        for offset in range(0,len(values),n):
            blended = [0.,0.,0.]
            total = 0.
            for lines,color in zip(specs,colors):
                heights = [values[offset+i]-(1-t)*values[offset+a]-t*values[offset+b] for a,i,b,t in lines]
                score = max(0.,sorted(heights)[-2])
                total += score
                for j,c in enumerate(color):
                    blended[j] += score*c/255.
            maximum = max(maximum,total)
            for dest,value in zip(rgb,blended):
                dest.append(value)
    return rgb,maximum or 1.


def phase_pixel(field,index):
    channels,scale = field
    return phase_color(tuple(c[index] for c in channels),scale)


def phase_color(values,scale):
    # Draw the same hue against white in the native map and the virtual section.
    strength = max(values)
    if strength<=0:
        return b"\xff"*3
    opacity = min(1.,strength/scale)**.65
    return bytes(round(255*(1-opacity+opacity*v/strength)) for v in values)
