"""Where the spec's data files live: inside the installed package, or at the root of a checkout."""

from __future__ import annotations

import os
from importlib import resources
from pathlib import Path

CHECKOUT_ROOT = Path(__file__).resolve().parents[2]  # the repository root, when this runs from a checkout


def data_path(name: str) -> Path:
    """The data file `name` (`bridle.ksy`, `vectors.yaml`, ...). The wheel carries them under `bridle/data/`;
    in a checkout they are the files at the repository root, so there is one copy of each.

    `BRIDLE_DATA_DIR` names a directory to read them from instead. tools/wire_guard.py sets it to render the
    generators on the inputs of another version of the repository."""
    override = os.environ.get("BRIDLE_DATA_DIR")
    if override:
        return Path(override) / name
    packaged = Path(str(resources.files("bridle").joinpath("data", name)))
    return packaged if packaged.is_file() else CHECKOUT_ROOT / name
