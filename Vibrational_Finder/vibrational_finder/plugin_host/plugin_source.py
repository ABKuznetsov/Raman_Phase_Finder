"""Build a local plugin from pasted UTF-8 files. Never import the submitted code."""
import ast
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plugins.package_store import inspect_package, _unique_pairs

_HEADER = re.compile(r"^# file: ([^\n]+)$", re.MULTILINE)
_SIMPLE = {
    "estimate": ("processing.baseline", "background_worker_v1", "refresh_background_methods"),
    "smooth": ("processing.smoothing", "processing_worker_v1", "refresh_processing_methods"),
    "detect": ("processing.band_detection", "processing_worker_v1", "refresh_processing_methods"),
}


def _simple_module(code):
    module = ast.parse(code)
    functions = [f for f in module.body if isinstance(f, ast.FunctionDef) and f.name in _SIMPLE]
    if len(functions) != 1:
        raise ValueError(tr("Include plugin.json or define one function named smooth, estimate or detect."))
    fn = functions[0]
    if (len(fn.args.posonlyargs + fn.args.args) != 2 or any(x is None for x in fn.args.kw_defaults)
            or any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn))):
        raise ValueError(tr("The function must accept (spectrum, parameters) and return a dictionary."))
    slot, runtime, activation = _SIMPLE[fn.name]
    ident = "local-" + fn.name + "-" + sha256(code.encode()).hexdigest()[:12]
    return dict(id=ident, version="1.0.0", author=tr("Local code"), api_version=1, sdk_version=1,
                runtime=runtime, activation=activation, permissions=["runtime.python.trusted"],
                contributions=[dict(slot=slot, id=ident + "." + fn.name, label=ident, parameters=[], placements=[])],
                sources=["payload/__init__.py"])


def _files(text):
    if len(text.encode()) > 2 * 1024**2:
        raise ValueError(tr("For more than 2 MiB of source text, use a ZIP file."))
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    fence = re.fullmatch(r"```(?:python|py|text|plaintext)?[ \t]*\n(.*)\n```[ \t]*", text, re.S)
    if fence:
        text = fence.group(1)
    parts = _HEADER.split(text)
    if len(parts) == 1:
        code = text + "\n"
        return _simple_module(code), {"payload/__init__.py": code}
    if parts[0].strip():
        raise ValueError(tr("Remove the text before the first # file: line."))
    files = {}
    seen = set()
    for name, body in zip(parts[1::2], parts[2::2], strict=True):
        name = name.strip()
        if (name.casefold() in seen or not re.fullmatch(
                r"plugin\.json|payload/model\.json|payload/(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*\.py", name, re.ASCII)):
            raise ValueError(tr("Invalid or repeated filename: {name}").format(name=name))
        seen.add(name.casefold())
        files[name] = body[1:] if body.startswith("\n") else body
    if "plugin.json" not in files:
        raise ValueError(tr("The # file: plugin.json section is missing."))
    manifest = json.loads(files.pop("plugin.json"), object_pairs_hook=_unique_pairs)
    return manifest, files


def _build(text, path):
    manifest, files = _files(text)
    if not isinstance(manifest, dict):
        raise ValueError(tr("plugin.json must contain a JSON object."))
    names = manifest.pop("sources", None)
    if (not isinstance(names, list) or not all(isinstance(n, str) for n in names)
            or not names or len(names) != len(files) or set(names) != set(files) or "files" in manifest):
        raise ValueError(tr("List each payload file once in sources. Raman calculates files and SHA-256."))
    manifest["files"] = {}
    for name, source in files.items():
        if name.endswith(".py"):
            compile(source, name, "exec", dont_inherit=True)
        manifest["files"][name] = sha256(source.encode()).hexdigest()
    files["plugin.json"] = json.dumps(manifest, ensure_ascii=False, allow_nan=False)
    with ZipFile(path, "x") as archive:
        for name, source in files.items():
            archive.writestr(ZipInfo(name), source.encode(), compress_type=ZIP_DEFLATED)
    return inspect_package(path)


@contextmanager
def source_package(text):
    with TemporaryDirectory(prefix="raman-source-") as directory:
        path = Path(directory) / "plugin.zip"
        try:
            preview = _build(text, path)
        except (SyntaxError, json.JSONDecodeError) as exc:
            raise ValueError(tr("Syntax error in {file}, line {line}.").format(
                file=getattr(exc, "filename", None) or "plugin.json", line=exc.lineno)) from exc
        except (RecursionError, TypeError, OverflowError) as exc:
            raise ValueError(tr("Check the structure of the plugin description and source code.")) from exc
        yield path, preview.manifest
