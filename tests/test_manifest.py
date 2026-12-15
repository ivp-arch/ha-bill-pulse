"""Manifest checks."""

import json
from pathlib import Path


def test_manifest_keys_and_version():
    m = json.loads(Path("custom_components/bill_pulse/manifest.json").read_text())
    keys = list(m)
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])
    assert m["domain"] == "bill_pulse"
    assert m["version"] == "0.10.0"
    assert m["iot_class"] == "cloud_polling"
    assert m["config_flow"] is True
