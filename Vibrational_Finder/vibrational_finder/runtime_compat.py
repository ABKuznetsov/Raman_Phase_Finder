"""Version constraints shared by the dependency-free launcher and plugin host."""
from __future__ import annotations

from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
import operator
import re
import sys


_OPS = {"==": operator.eq, "!=": operator.ne, ">=": operator.ge, "<=": operator.le,
        ">": operator.gt, "<": operator.lt}
_RELEASE = r"([0-9]+(?:\.[0-9]+){0,3})(?:(a|b|rc)([0-9]+))?"
_LIMIT = re.compile(r"(==|!=|>=|<=|>|<)\s*(" + _RELEASE + r")")
_PACKAGE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")


def _parts(text):
    release, stage, step = re.fullmatch(_RELEASE, text).groups()
    numbers = tuple(map(int, release.split(".")))
    return numbers + (0,) * (4 - len(numbers)) + ({"a": 0, "b": 1, "rc": 2, None: 3}[stage], int(step or 0))


def _bounds(spec):
    if not isinstance(spec, str) or not spec:
        raise ValueError("Expected a numeric version range.")
    for term in spec.split(","):
        match = _LIMIT.fullmatch(term.strip())
        if not match:
            raise ValueError(f"Invalid version constraint {term!r}.")
        yield match.group(1, 2)


def satisfies(value: str, spec: str) -> bool:
    """Compare public release numbers. Local build labels do not change bounds."""
    value = value.partition("+")[0]
    if not re.fullmatch(_RELEASE, value):
        return False
    actual = _parts(value)
    return all(_OPS[op](actual, _parts(bound)) for op, bound in _bounds(spec))


def package_version(name: str) -> str:
    """Accept split wheels, full PySide6 and packaged modules without dist-info."""
    try:
        return version(name)
    except PackageNotFoundError:
        if name == "pyside6-essentials":
            try:
                return version("PySide6")
            except PackageNotFoundError:
                name = "PySide6"
        elif name not in {"shiboken6", "numpy", "scipy", "pyqtgraph"}:
            raise
        try:
            return import_module(name).__version__
        except (ImportError, AttributeError) as exc:
            raise PackageNotFoundError(name) from exc


def intersection(name: str, *ranges: str) -> str:
    """Keep the strongest numeric bounds and report conflicts before running pip."""
    constraints = [pair for spec in ranges if spec for pair in _bounds(spec)]
    exact = next((v for op, v in constraints if op == "=="), None)
    if exact is None:
        lower = max(((v, op) for op, v in constraints if op.startswith(">")),
                    key=lambda x: (_parts(x[0]), x[1] == ">"), default=None)
        upper = min(((v, op) for op, v in constraints if op.startswith("<")),
                    key=lambda x: (_parts(x[0]), x[1] == "<="), default=None)
        if not (lower and upper) or _parts(lower[0]) < _parts(upper[0]):
            limits = [op + v for v, op in (item for item in (lower, upper) if item)]
            limits.extend("!=" + v for op, v in constraints if op == "!=")
            return ",".join(dict.fromkeys(limits))
        exact = lower[0]
    if all(_OPS[op](_parts(exact), _parts(v)) for op, v in constraints):
        return "==" + exact
    raise ValueError(f"Conflicting {name} requirements: " + ", ".join(ranges))


def plugin_constraints(raw: dict) -> dict[str, str]:
    """A trusted plugin can request versioned Python distributions by name."""
    fields = raw.get("runtime_requires", {})
    if not isinstance(fields, dict):
        raise ValueError("Expected a runtime_requires object.")
    result = {}
    for key, spec in fields.items():
        if not isinstance(key, str):
            raise ValueError("Expected a distribution name in runtime_requires.")
        name = re.sub(r"[-_.]+", "-", key.lower())
        if name == "pyside6":
            name = "pyside6-essentials"
        if not _PACKAGE.fullmatch(name) or name in result:
            raise ValueError(f"Unexpected or duplicate runtime requirement {key!r}.")
        if not isinstance(spec, str) or not 0 < len(spec) <= 128:
            raise ValueError(f"Invalid runtime range for {key!r}.")
        result[name] = ",".join(op + bound for op, bound in _bounds(spec))
    return result


def check_current_runtime(raw: dict) -> None:
    """Also check a plugin enabled live, before executing any of its modules."""
    for name, spec in plugin_constraints(raw).items():
        try:
            actual = sys.version.split()[0] if name == "python" else package_version(name)
        except PackageNotFoundError:
            actual = "missing"
        if not satisfies(actual, spec):
            raise ValueError(f"{raw['id']} needs {name}{spec}, found {actual}. Restart Raman to select an environment.")
