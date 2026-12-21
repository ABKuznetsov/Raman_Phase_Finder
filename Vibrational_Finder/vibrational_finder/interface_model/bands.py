"""Shared band editor columns and input shape."""

BAND_COLUMNS = (
    ("Position", "position", True),
    ("Intensity", "intensity", True),
    ("Width", "width", True),
    ("Prominence", "prominence", True),
    ("Mode", "mode", False),
    ("Assignment", "assignment", False),
    ("Symmetry", "symmetry", False),
    ("Polarization", "polarization", False),
    ("Orientation", "orientation", False),
    ("Comment", "source_comment", False),
    ("Confidence", "confidence", True),
)
BAND_FIELDS = {key: numeric for _, key, numeric in BAND_COLUMNS}


def band_cell(value):
    return (type(value) is list and len(value) == 3 and type(value[0]) is int and value[0] >= 0
            and type(value[1]) is str and value[1] in BAND_FIELDS and type(value[2]) is str)
