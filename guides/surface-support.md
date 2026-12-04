# Microsoft Surface Support

Microsoft Surface devices (especially the Surface Laptop 2) are a good hardware target for Purple Computer: widely available used, good build quality, and solid Linux support with minor tweaks.

This guide covers what's needed to get full functionality on Surface hardware.

---

## Tested Devices

| Device | Status | Notes |
|---|---|---|
| Surface Laptop 2 | Works with tweaks | Needs `i915.enable_dpcd_backlight=1` for backlight control |

Other Surface devices (Laptop 3/4/5, Pro, Go, Book) likely need similar fixes. Update this table as devices are tested.

---

## Display Brightness Control

### The problem

On Surface Laptop 2, the display output shows as `None-1` in xrandr with no CRTC (CRT Controller) associated. This means:

- `xrandr --brightness` and `--gamma` silently fail ("need crtc to set gamma on")
- `/sys/class/backlight/` is empty (no kernel backlight interface)
- `xgamma` runs without errors but has no visible effect
- The "Adjust Display" menu in Purple Computer does nothing

The root cause: the i915 (Intel graphics) driver defaults to PWM backlight control, which doesn't work on the Surface's eDP panel. The driver needs to be told to use DPCD (DisplayPort Configuration Data) backlight control over the AUX channel instead.

### The fix

Add this kernel parameter:

```
i915.enable_dpcd_backlight=1
```

This tells the i915 driver to use DPCD registers for backlight control, which:

- Populates `/sys/class/backlight/intel_backlight/`
- Makes xrandr brightness/gamma work properly
- Gives the "Adjust Display" menu in Purple Computer working controls

### Where to add it

**Per-device only. Never add this to the golden image.** This parameter used to ship in the golden image GRUB config and was removed in commit `2b9dc89`: it forces DPCD backlight on instead of letting the driver detect it, and it black-screened older Intel MacBooks and ThinkPads. See `guides/intel-display-tuning.md` for the full precedent. Purple ships on diverse hardware, so a tweak that helps Surface panels cannot ride along globally.

**On a running Surface** (temporary test): edit `/boot/grub/grub.cfg` and add the parameter to the `linux` line, then reboot.

### Graceful degradation

If the kernel parameter isn't set (or on hardware where xrandr can't control the display), Purple Computer detects this at startup and hides the "Adjust Display" option from the parent menu. The detection works by running a no-op xrandr brightness command and checking for "need crtc" errors.

See `purplecomputer/rooms/parent_menu.py`: `display_control_available()`.

---

## linux-surface Kernel

The [linux-surface](https://github.com/linux-surface/linux-surface) project provides a patched kernel with better Surface support. For Purple Computer, the stock Ubuntu kernel with the right kernel parameters may be sufficient, but the linux-surface kernel is worth considering if:

- Touchscreen support is needed (Purple Computer doesn't currently use it)
- Battery reporting is unreliable
- Other hardware-specific issues arise

The linux-surface kernel provides:
- Better power management for Surface devices
- Surface Aggregator Module (SAM) support for newer Surface models (4th gen+)
- Improved display, battery, and thermal handling

For Surface Laptop 2 specifically, the stock kernel with `i915.enable_dpcd_backlight=1` appears to be enough for Purple Computer's needs (keyboard via evdev, audio, display).

---

## Known Issues

### Built-in keyboard missing after boot (Surface Laptop)

Seen on a first-generation Surface Laptop (DMI name `Surface Laptop`), now and then, most often on the first boot after an install with the Purple Key still plugged in. Purple looks frozen: the screen is up, no key does anything, and only the power button works. A USB keyboard works at once.

The keyboard hangs off the Surface Aggregator, an embedded controller the kernel talks to over a serial port. On a bad boot its driver (`surface_serial_hub`) fails within a millisecond of the port appearing and the kernel never retries, so the keyboard (`MSHW0096`) is never created:

```
serial serial0: tty port ttyS4 registered
WARNING: ... ssam_controller_destroy ... ssam_serial_hub_probe [surface_aggregator]
```

`/var/log/purple/evdev.log` then says `only the keyd virtual keyboard found, no physical keyboard enumerated`. Why the driver fails is not known; it is over too fast to be the controller timing out.

Binding the driver again brings the keyboard up, and Purple adopts it within two seconds:

```bash
echo serial0-0 | sudo tee /sys/bus/serial/drivers/surface_serial_hub/bind
```

`purple-surface-keyboard.service` (`scripts/purple-surface-keyboard.sh`) does this on every boot for a serial device left without a driver, up to five tries, and says what it did in the journal (`journalctl -u purple-surface-keyboard`). Machines without that driver are untouched.

### xrandr output name `None-1`

Without the DPCD backlight fix, xrandr reports the display as `None-1` rather than a standard name like `eDP-1`. This is cosmetic when the DPCD fix is applied and xrandr works properly. If it persists after the fix, it doesn't affect functionality.

---

## References

- [linux-surface project](https://github.com/linux-surface/linux-surface)
- [i915 DPCD backlight issue](https://gitlab.freedesktop.org/drm/i915/kernel/-/issues/3400)
- [Arch Wiki: Backlight](https://wiki.archlinux.org/title/Backlight) (general Linux backlight troubleshooting)
- [Intel backlight kernel docs](https://docs.kernel.org/gpu/backlight.html)
