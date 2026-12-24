"""install.sh with no internal disk: a Dell whose NVMe drive is hidden by RAID On
gets the marker for its own BIOS steps, a model with no AHCI choice gets the one
for the Key's boot menu switch, and everything else gets the plain error."""

import subprocess
from pathlib import Path

import pytest

from tests.test_install_swap import INSTALL_SH, _extract_function

VARIANTS = Path(__file__).parent.parent / "config" / "grub" / "purple-variants.cfg"
FUNCTIONS = ("load_grub_vars", "dmi_matches", "remapped_nvme_count", "no_target_error")


def _run(tmp_path, vendor, counts, product="Latitude 5480", bios="1.6.4"):
    (tmp_path / "dmi").mkdir()
    for name, value in (("sys_vendor", vendor), ("product_name", product), ("bios_version", bios)):
        (tmp_path / "dmi" / name).write_text(value + "\n")
    for i, count in enumerate(counts):
        dev = tmp_path / "ahci" / f"0000:00:1{i}.0"
        dev.mkdir(parents=True)
        if count is not None:
            (dev / "remapped_nvme").write_text(f"{count}\n")
    functions = "\n".join(_extract_function(INSTALL_SH, name) for name in FUNCTIONS)
    script = f"""
set -eo pipefail
AHCI_SYSFS={tmp_path}/ahci
DMI_DIR={tmp_path}/dmi
GRUB_VARIANTS={VARIANTS}
error() {{ echo "[ERROR] $1" >&2; exit 1; }}
{functions}
no_target_error
"""
    r = subprocess.run(["bash", "-c", script], timeout=30, capture_output=True, text=True)
    assert r.returncode == 1
    return r.stderr


@pytest.mark.parametrize("vendor, counts, marker, technical", [
    ("Dell Inc.", [1], True, True),
    ("Dell Inc.", [None, 2], True, True),
    ("HP", [1], False, True),          # cause known, BIOS steps not: support message
    ("Dell Inc.", [0], False, False),  # RAID On with nothing hidden
    ("Dell Inc.", [None], False, False),
    ("Dell Inc.", [], False, False),
])
def test_no_target(tmp_path, vendor, counts, marker, technical):
    err = _run(tmp_path, vendor, counts)
    assert ("[PURPLE-DELL-RAID-ON]" in err) == marker
    assert "[PURPLE-AHCI-SWITCH]" not in err
    assert ("remapped NVMe" in err) == technical
    assert "No target disk found" in err


@pytest.mark.parametrize("product, bios, counts, marker", [
    ("Inspiron 7490", "1.25.0", [1], True),
    ("Inspiron 7490", "1.25.0", [], True),    # "Disabled" picked: the controller is off
    ("Inspiron 7490", "1.25.0", [0], False),  # already AHCI and still no drive: not the switch again
    ("Inspiron 7490", "1.6.0", [1], True),
    ("Inspiron 7490", "1.12.1", [1], False),  # nobody has confirmed the setting on this BIOS
    ("Inspiron 7490", "11.25.0", [1], False),
    ("Latitude 7490", "1.25.0", [1], False),
    ("Inspiron 7490 2n1", "1.25.0", [1], False),
])
def test_model_without_an_ahci_choice(tmp_path, product, bios, counts, marker):
    err = _run(tmp_path, "Dell Inc.", counts, product, bios)
    assert ("[PURPLE-AHCI-SWITCH]" in err) == marker
    # Its setup screen has no AHCI to change to, so never the plain Dell steps.
    assert ("[PURPLE-DELL-RAID-ON]" in err) == (product != "Inspiron 7490" and bool(counts))
    assert "No target disk found" in err
