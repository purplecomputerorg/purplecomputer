"""install.sh with no internal disk: a Dell whose NVMe drive is hidden by RAID On
gets the marker for its own BIOS steps; everything else gets the plain error."""

import subprocess

import pytest

from tests.test_install_swap import INSTALL_SH, _extract_function


def _run(tmp_path, vendor, counts):
    (tmp_path / "dmi").mkdir()
    (tmp_path / "dmi" / "sys_vendor").write_text(vendor + "\n")
    for i, count in enumerate(counts):
        dev = tmp_path / "ahci" / f"0000:00:1{i}.0"
        dev.mkdir(parents=True)
        if count is not None:
            (dev / "remapped_nvme").write_text(f"{count}\n")
    script = f"""
set -eo pipefail
AHCI_SYSFS={tmp_path}/ahci
DMI_DIR={tmp_path}/dmi
error() {{ echo "[ERROR] $1" >&2; exit 1; }}
{_extract_function(INSTALL_SH, 'remapped_nvme_count')}
{_extract_function(INSTALL_SH, 'no_target_error')}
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
    assert ("remapped NVMe" in err) == technical
    assert "No target disk found" in err
