"""A present tiles module that fails to import must not be hidden by the labels-test stub."""

import importlib
import importlib.util
from pathlib import Path

import pytest

_LABELS = Path(__file__).resolve().parent / "test_remote_labels.py"


def test_present_tiles_import_error_is_not_swallowed(monkeypatch):
    """ImportError from a found tiles module used to be caught and ignored.

    The stub is installed only so remote can be imported when tiles is absent. If tiles is
    present, setup must reload remote against it; swallowing the error leaves merge_labels
    bound to whatever the stubbed import produced.
    """
    assert importlib.util.find_spec("atlas_realms.tiles") is not None  # the module is present
    real_import = importlib.import_module

    def _import_module(name, package=None):
        if name == "atlas_realms.tiles":
            raise ImportError("simulated tiles import failure")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _import_module)
    spec = importlib.util.spec_from_file_location("remote_labels_import_probe", _LABELS)
    module = importlib.util.module_from_spec(spec)
    with pytest.raises(ImportError, match="simulated tiles import failure"):
        spec.loader.exec_module(module)
