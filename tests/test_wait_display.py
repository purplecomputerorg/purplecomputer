"""purple-wait-display must hold X back while the firmware framebuffer is still
there, wherever the kernel puts it in the device tree. Kernel 6.11+ parents it
under the PCI graphics device; reading that as the real GPU ended the wait at
once and X died when i915 loaded (HP 14 N150 on 6.18, black screen)."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PCI_GPU = "devices/pci0000:00/0000:00:02.0"


def _card(sys, card, connector, device, driver=None, bus="pci"):
    """One DRM card with one connected connector, on `device` (relative to sys)."""
    dev = sys / device
    (dev / "drm" / card / f"{card}-{connector}").mkdir(parents=True)
    (dev / "drm" / card / f"{card}-{connector}" / "status").write_text("connected\n")
    (dev / "drm" / card / "device").symlink_to(dev)
    if driver:
        (sys / "bus" / bus / "drivers" / driver).mkdir(parents=True, exist_ok=True)
        (dev / "driver").symlink_to(sys / "bus" / bus / "drivers" / driver)
    (sys / "class" / "drm").mkdir(parents=True, exist_ok=True)
    (sys / "class" / "drm" / card).symlink_to(dev / "drm" / card)
    (sys / "class" / "drm" / f"{card}-{connector}").symlink_to(dev / "drm" / card / f"{card}-{connector}")


def _run(sys):
    (sys / PCI_GPU).mkdir(parents=True, exist_ok=True)
    (sys / PCI_GPU / "class").write_text("0x030000\n")
    log = sys.parent / "boot.log"
    subprocess.run(["sh", str(ROOT / "scripts" / "purple-wait-display.sh")], check=True,
                   env={**os.environ, "PURPLE_SYS": str(sys), "PURPLE_BOOT_LOG": str(log), "PURPLE_WAIT_MAX": "1"})
    return log.read_text()


FIRMWARE_UNDER_PCI = (PCI_GPU + "/simple-framebuffer.0", "simple-framebuffer", "platform")
FIRMWARE_UNDER_PLATFORM = ("devices/platform/simple-framebuffer.0", "simple-framebuffer", "platform")


@pytest.mark.parametrize("firmware", [FIRMWARE_UNDER_PCI, FIRMWARE_UNDER_PLATFORM])
def test_firmware_framebuffer_alone_never_counts_as_ready(tmp_path, firmware):
    _card(tmp_path / "sys", "card0", "Unknown-1", *firmware)
    log = _run(tmp_path / "sys")
    assert "card0-Unknown-1 = connected (firmware)" in log
    assert "Display ready" not in log and "No connected display found" in log


def test_waits_while_firmware_framebuffer_sits_beside_a_ready_gpu(tmp_path):
    _card(tmp_path / "sys", "card0", "Unknown-1", *FIRMWARE_UNDER_PCI)
    _card(tmp_path / "sys", "card1", "HDMI-A-1", "devices/pci0000:00/0000:01:00.0", "nouveau")
    (tmp_path / "sys" / "devices/pci0000:00/0000:01:00.0" / "class").write_text("0x030000\n")
    assert "Display ready" not in _run(tmp_path / "sys")


@pytest.mark.parametrize("card", [
    ("card1", "eDP-1", PCI_GPU, "i915", "pci"),
    ("card0", "Virtual-1", PCI_GPU + "/virtio0", "virtio_gpu", "virtio"),
    ("card1", "HDMI-A-1", "devices/platform/gpu", "vc4-drm", "platform"),
])
def test_real_gpu_is_ready_at_once(tmp_path, card):
    _card(tmp_path / "sys", *card)
    assert f"Display ready: {card[0]}-{card[1]} (waited 0 half-seconds" in _run(tmp_path / "sys")


def test_usb_display_is_not_a_gpu(tmp_path):
    _card(tmp_path / "sys", "card0", "USB-1", "devices/pci0000:00/0000:00:14.0/usb1/1-1/1-1:1.0", "appletbdrm", "usb")
    (tmp_path / "sys" / "devices/pci0000:00/0000:00:14.0" / "class").write_text("0x0c0330\n")
    log = _run(tmp_path / "sys")
    assert "card0-USB-1 = connected (other)" in log and "Display ready" not in log
