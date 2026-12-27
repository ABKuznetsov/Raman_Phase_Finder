"""Unicode labels remain ordinary text in projects and exported figures."""

_KEYS = "0123456789+-"
_LOWER = "₀₁₂₃₄₅₆₇₈₉₊₋"
_UPPER = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻"
_SHIFTED = dict(zip(")!@#$%^&*(_=", "0123456789-+"))
MAC_KEYS = dict(zip((29, 18, 19, 20, 21, 23, 22, 26, 28, 25, 24, 27), _KEYS))


def index_character(key, upper):
    key = _SHIFTED.get(key, key)
    if len(key) == 1 and key in _KEYS:
        return (_UPPER if upper else _LOWER)[_KEYS.index(key)]
    return ""


def spectrum_caption(number, name):
    return (f"{number:02d}" if number else "–") + "  " + name
