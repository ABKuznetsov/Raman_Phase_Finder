"""Standalone NumPy reader for trusted Core workers. No project or plugin imports."""
import numpy as np


def regular_xy(text):
    # The regular RRUFF layout has a header followed by two numeric columns.
    # Let the original reader handle mixed metadata and nonstandard rows.
    from io import StringIO

    data, marker, tail = text.partition("##END=")
    # Ignore only whole header lines, never an inline '#' in a malformed value.
    if tail.strip() or (marker and not data.endswith(("\r", "\n"))):
        return None
    start = 0
    while data.startswith("#", start):
        end = data.find("\n", start)
        if end < 0:
            return None
        start = end + 1
    data = data[start:].strip()
    if not data or "#" in data:
        return None
    try:
        values = np.loadtxt(StringIO(data.replace(",", " ")), comments=None, ndmin=2)
        if values.shape[1] == 2 and np.all(np.diff(values[:, 0]) > 0):
            return values[:, 0], values[:, 1]
    except ValueError:
        pass
    return None

def resample(points, x):
    u, v = points
    if min(u[-1], x[-1]) - max(u[0], x[0]) < .5 * np.ptp(x):
        return None
    return np.interp(x, u, v, left=0., right=0.)


if __name__ == "__main__":
    import json
    import sys
    import zipfile
    from contextlib import ExitStack

    with open(sys.argv[1], encoding="utf8") as file:
        axis, rows = json.load(file)
    x = np.asarray(axis)
    result = np.full((len(rows), len(x)), np.nan)
    with ExitStack() as stack:
        archives = {}
        for i, (path, member) in enumerate(rows):
            if path not in archives:
                archives[path] = stack.enter_context(zipfile.ZipFile(path))
            try:
                points = regular_xy(archives[path].read(member).decode("utf8", "ignore"))
            except (KeyError, OSError, zipfile.BadZipFile):
                continue
            if points and len(points[0]) >= 15 and all(np.isfinite(v).all() for v in points):
                values = resample(points, x)
                if values is not None:
                    result[i] = values
    np.save(sys.argv[2], result, allow_pickle=False)
