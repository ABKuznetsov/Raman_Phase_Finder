"""Build the platform-independent shell and its GitHub release catalogue."""
import argparse
import base64
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import re
from zipfile import ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]


def build(output, notes, root=ROOT):
    source = root / "Vibrational_Finder"
    package = source / "vibrational_finder"
    version = json.loads((source / "app.json").read_text())["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or (
        f'APP_VERSION = "{version}"' not in (package / "metadata.py").read_text()
    ):
        raise ValueError("Inconsistent shell version")
    output.mkdir(parents=True, exist_ok=True)
    name = f"raman_shell-{version}-py3-none-any.whl"
    info = f"raman_shell-{version}.dist-info"
    files = {}
    for path in sorted(package.rglob("*")):
        rel = path.relative_to(package)
        if rel.parts[0] == "ui" or rel.as_posix() == "apps/finder_gui_next.py":
            continue
        if path.is_file() and not path.is_symlink() and (path.suffix == ".py" or
                (rel.parts[0] == "resources" and path.suffix in {".png", ".txt"})):
            files[path.relative_to(source).as_posix()] = path.read_bytes()
    files[info + "/METADATA"] = (
        f"Metadata-Version: 2.1\nName: raman-shell\nVersion: {version}\nRequires-Python: >=3.11\n"
    ).encode()
    files[info + "/WHEEL"] = b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    record = io.StringIO()
    writer = csv.writer(record)
    for path, body in files.items():
        digest = base64.urlsafe_b64encode(sha256(body).digest()).rstrip(b"=").decode()
        writer.writerow((path, "sha256=" + digest, len(body)))
    writer.writerow((info + "/RECORD", "", ""))
    files[info + "/RECORD"] = record.getvalue().encode()
    with ZipFile(output / name, "w") as archive:
        for path, body in files.items():
            entry = ZipInfo(path)
            entry.create_system = 3
            archive.writestr(entry, body, compress_type=ZIP_STORED)
    payload = (output / name).read_bytes()
    repo = json.loads((root / "toolkit/manifest.json").read_text())["repository"]
    data = {"app_id": "ir_raman_phase_finder", "manifest_version": 1, "shell": {
        "version": version, "host_api": 1, "sdk_api": 1, "name": name, "summary": notes,
        "url": f"{repo}/releases/download/v{version}/{name}",
        "sha256": sha256(payload).hexdigest(), "size_bytes": len(payload)}}
    (output / "layers.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output / name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--notes", required=True, help="Short release notes")
    args = parser.parse_args()
    print(build(args.output, args.notes))
