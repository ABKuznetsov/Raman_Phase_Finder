"""Simultaneous positive peak fit. No library or phase information is used."""
from dataclasses import dataclass
import numpy as np
from scipy.optimize import least_squares
from scipy.signal import find_peaks, peak_widths
from scipy.ndimage import gaussian_filter1d


@dataclass
class Fit:
    x: np.ndarray
    background: np.ndarray
    components: np.ndarray
    model: np.ndarray
    residual: np.ndarray
    rows: list
    rmse: float
    r2: float
    limited: bool


def fit(x, y, *, profile=0, baseline=1, lower=0., upper=0., limit=8,
        threshold=4., wmin=0., wmax=0., seeds=(), drift=None, robust=False, shoulders=False, shared=False,
        cancelled=lambda: False):
    x, y = np.asarray(x, float), np.asarray(y, float)
    if x.ndim != 1 or x.shape != y.shape or not np.isfinite([x,y]).all():
        raise ValueError("data")
    if lower or upper:
        if lower >= upper:
            raise ValueError("range")
        keep = (x >= lower) & (x <= upper)
        x, y = x[keep], y[keep]
    if len(x) < 12:
        raise ValueError("range")
    order = np.argsort(x)
    x, y = x[order], y[order]
    if np.any(np.diff(x) <= 0):
        raise ValueError("axis")
    dx, span, scale = np.median(np.diff(x)), np.ptp(x), np.ptp(y)
    if not scale:
        raise ValueError("empty")
    lo, hi = max(wmin,dx), wmax or span/2
    if hi <= lo:
        raise ValueError("width")
    u = 2*(x-x[0])/span-1
    # Fit the polynomial jointly with the profiles, using a lower envelope only for seeds.
    basis = np.vander(u,baseline+1,increasing=True) if baseline >= 0 else np.empty((len(x),0))
    signal = y/scale
    coeff = np.linalg.lstsq(basis,signal,rcond=None)[0]
    for _ in range(8):
        weights = np.where(signal > basis@coeff, .12, 1.)
        coeff = np.linalg.lstsq(basis*weights[:,None],signal*weights,rcond=None)[0]
    raw = signal-basis@coeff
    diff = np.diff(raw,2)
    noise = np.median(abs(diff-np.median(diff)))/(.67449*np.sqrt(6))
    smooth = gaussian_filter1d(raw, .85)
    if seeds:
        centres = np.sort(seeds)
        if len(set(seeds))!=len(seeds) or centres[0]<x[0] or centres[-1]>x[-1]:
            raise ValueError("centres")
        widths = np.full(len(seeds), min(span/12, np.min(np.diff(centres)) if len(seeds)>1 else span))
    else:
        peaks, props = find_peaks(smooth,prominence=max(1e-6,threshold*noise),width=1.5)
        if shoulders:
            grid = np.linspace(x[0],x[-1],len(x))
            curvature = -gaussian_filter1d(np.interp(grid,x,raw),2.,order=2)
            sigma = np.median(abs(curvature-np.median(curvature)))/.67449
            candidates = find_peaks(curvature,prominence=max(1e-6,threshold*sigma),distance=4)[0]
            candidates = np.unique(np.searchsorted(x,grid[candidates]))
            extra = [j for j in candidates if smooth[j]>threshold*noise
                     and all(abs(x[j]-x[i])>2*dx for i in peaks)]
        else:
            extra = []
        if not len(peaks) and not extra:
            raise ValueError("empty")
        idx = np.sort(peaks[np.argsort(props["prominences"])[-limit:]])
        centres = x[idx]
        left,right = peak_widths(smooth,idx)[2:]
        widths = np.interp(right,np.arange(len(x)),x)-np.interp(left,np.arange(len(x)),x)
        if extra:
            extra = sorted(extra,key=lambda j:-smooth[j])[:limit-len(idx)]
            centres = np.r_[centres,x[extra]]
            widths = np.r_[widths,np.full(len(extra),5*dx)]
            order = np.argsort(centres)
            centres, widths = centres[order], widths[order]
    # profile 0 = independently refined pseudo-Voigt mixing, 1 = Gaussian, 2 = Lorentzian.
    n = len(centres)
    if len(x) <= n*(2+int(drift!=0)+int(profile==0))+len(coeff):
        raise ValueError("range")
    mids = (centres[:-1]+centres[1:])/2
    radius = span if drift is None else drift
    start, low, high = list(coeff), [-np.inf]*len(coeff), [np.inf]*len(coeff)
    def block(values, lower, upper):
        start.extend(values)
        low.extend(lower)
        high.extend(upper)
    if drift!=0:
        block(centres,np.maximum(np.r_[x[0],mids],centres-radius),
              np.minimum(np.r_[mids,x[-1]],centres+radius))
    block(np.maximum(.001,np.interp(centres,x,raw)),np.zeros(n),np.full(n,np.inf))
    nw = 1 if shared else n
    if shared:
        widths = [np.median(widths)]
    block(np.clip(widths,lo,hi),np.full(nw,lo),np.full(nw,hi))
    if not profile:
        block(np.full(n,.5),np.zeros(n),np.ones(n))
    def evaluate(p):
        if cancelled():
            raise InterruptedError()
        bg = basis@p[:len(coeff)]
        k = len(coeff)
        pos = centres if drift==0 else p[k:k+n]
        k += n if drift!=0 else 0
        amp, width = p[k:k+n],np.broadcast_to(p[k+n:k+n+nw],(n,))
        eta = p[k+n+nw:] if not profile else np.full(n,float(profile-1))
        z = (2*(x[:,None]-pos)/width)**2
        peaks = amp*((1-eta)*np.exp(-np.log(2)*z)+eta/(1+z))
        return bg, peaks, pos, amp, width, eta
    def objective(p):
        bg, peaks, *_ = evaluate(p)
        return bg+peaks.sum(axis=1)-signal
    opt = least_squares(objective,start,bounds=(low,high),x_scale='jac',max_nfev=250,
                        loss='soft_l1' if robust else 'linear',f_scale=max(noise,.001))
    if not opt.success:
        raise ValueError("convergence")
    bg, peaks, pos, amp, width, eta = evaluate(opt.x)
    bg, peaks, amp = bg*scale, peaks.T*scale, amp*scale
    model = bg+peaks.sum(axis=0)
    residual = y-model
    area = amp*width*((1-eta)*np.sqrt(np.pi/np.log(2))+eta*np.pi)/2
    if area.sum() <= scale*dx*1e-7:
        raise ValueError("empty")
    rows = list(zip(pos,amp,width,area,100*area/area.sum(),eta))
    return Fit(x,bg,peaks,model,residual,rows,float(np.sqrt(np.mean(residual**2))),
               float(1-residual@residual/np.sum((y-y.mean())**2)),
               bool(np.any(opt.active_mask[:len(start)-n if not profile else len(start)])))
