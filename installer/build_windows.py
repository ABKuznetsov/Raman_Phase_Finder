"""Stage the same lean Windows x64 payload for portable testing and Inno Setup."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from stage_raman_release import stage


def build(output: Path, archive: Path | None, compiler: Path | None):
    app = json.loads((ROOT / "Vibrational_Finder/app.json").read_text(encoding="utf-8"))
    version = app["version"]
    with tempfile.TemporaryDirectory(prefix="raman-win-") as work:
        source, assets = Path(work) / "prog", Path(work) / "dist"
        plugins = Path(work) / "plugins"
        assets.mkdir()
        stage(ROOT, source, plugins=plugins, python_target="x86_64-pc-windows-msvc", python_archive=archive)
        output.mkdir(exist_ok=True, parents=True)
        for file in ("run_finder.bat", "icon.ico", "toolkit/native_python.ps1",
                     "toolkit/launch_ir_raman_phase_finder_preview.ps1", "toolkit/updater.py",
                     "toolkit/seed_probe.py", "toolkit/raman_bootstrap.py"):
            if not (source / file).is_file():
                raise FileNotFoundError(file)
        if compiler:
            # Use the imported Windows launcher and its independent Inno installer.
            scripts = Path(work) / "installer/windows"
            scripts.mkdir(parents=True)
            for name in ("Launcher.cs", "PluginInstall.cs", "build.ps1", "Raman.iss"):
                shutil.copyfile(ROOT / "installer/windows" / name, scripts / name)
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
                            "-File", str(scripts / "build.ps1"), "-Compiler", str(compiler.resolve())], check=True)
            exe = assets / f"Raman-Phase-Finder-{version}-Windows-x64-Setup.exe"
            with exe.open("rb") as stream:
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
            repo = json.loads((ROOT / "toolkit/manifest.json").read_text(encoding="utf-8"))["repository"]
            record = {"type": "installer", "platform": "windows", "arch": "x86_64", "name": exe.name,
                      "url": f"{repo}/releases/download/v{version}/{exe.name}", "sha256": sha,
                      "size_bytes": exe.stat().st_size}
            (assets / "windows-x64.asset.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        else:
            filename = f"Raman_Phase_Finder_Windows_x64_{version}_portable.zip"
            with zipfile.ZipFile(assets / filename, "w", zipfile.ZIP_DEFLATED) as bundle:
                for path in sorted(source.rglob("*")):
                    if path.is_file():
                        bundle.write(path, Path("Raman") / path.relative_to(source))
                for path in sorted(plugins.iterdir()):
                    bundle.write(path, path.relative_to(work))
        for path in sorted(plugins.iterdir()):
            print(shutil.copyfile(path, output / path.name))
        for path in sorted(assets.iterdir()):
            print(shutil.copyfile(path, output / path.name))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "installer/output")
    parser.add_argument("--python-archive", type=Path)
    parser.add_argument("--iscc", type=Path, help="Build EXE instead of portable ZIP with Inno Setup 6")
    args = parser.parse_args()
    build(args.output, args.python_archive, args.iscc)
