"""Portable plugin data embedded in RPFF, separate from standard results."""

from dataclasses import asdict
from hashlib import sha256
import json
from math import isfinite
import re

from .spectrum import Dataset, Mode, tensors


FORMAT = "raman-publication.dataset"
VERSION = 1
BLOCK = 1 << 20
MAX_RECORD = 4 * BLOCK
MAX_CATALOG = 32 * BLOCK


def snapshot(dataset, parameters):
    return dict(dataset=asdict(dataset), parameters=parameters)


def restore(data):
    source = data["dataset"]
    if not isinstance(source.get("digest"), str) or not re.fullmatch(r"[0-9a-f]{64}", source["digest"]):
        raise ValueError("The source checksum in the project is invalid.")
    if not 0 < len(source["modes"]) <= 1000:
        raise ValueError("Invalid mode list in the project.")
    modes = []
    for raw in source["modes"]:
        frequency = float(raw["frequency"])
        if not isfinite(frequency) or not 0 < frequency <= 12000 or type(raw["model"]) is not bool:
            raise ValueError("Invalid phonon mode in the project.")
        group = tensors(raw["tensors"]) if raw["tensors"] else ()
        fields = {k: str(raw.get(k, ""))[:128] for k in
                  ("vibration", "symmetry", "code", "direction", "atoms", "participation")}
        modes.append(Mode(frequency, str(raw["label"])[:128], group, raw["model"], **fields))
    dataset = Dataset(str(source["name"])[:120], str(source["source"])[:256], source["digest"],
                      tuple(modes), str(source.get("note", ""))[:512], str(source.get("member", ""))[:256],
                      "Lorentzian" if source.get("line_shape") == "Lorentzian" else "Gaussian")
    return dataset, data["parameters"]


def save(storage, data):
    dataset, parameters = restore(data)
    payload = json.dumps(snapshot(dataset, parameters), ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(payload) > MAX_RECORD:
        raise ValueError("The tensor set exceeds the plugin storage limit.")
    key = dataset.digest
    if dataset.member:
        key = sha256((key + "\n" + dataset.member).encode("utf-8")).hexdigest()
    if "experiment_id" in parameters:
        key = sha256(payload).hexdigest()
    storage.put("dataset-" + key, (payload[i:i+BLOCK] for i in range(0, len(payload), BLOCK)),
                format_id=FORMAT, schema_version=VERSION,
                metadata={"title": dataset.name, "source": dataset.source, "source_sha256": dataset.digest})


def records(storage):
    total = 0
    try:
        assets = storage.list()
    except PermissionError:
        return []
    saved = []
    for item in assets:
        if item.format_id != FORMAT or item.schema_version != VERSION:
            continue
        if not 0 < item.size <= MAX_RECORD or total + item.size > MAX_CATALOG:
            raise ValueError("Stored Raman datasets exceed the reading limit.")
        raw = b"".join(storage.read(item.name, i, min(BLOCK, item.size-i)) for i in range(0, item.size, BLOCK))
        saved.append(json.loads(raw))
        total += item.size
    return saved
