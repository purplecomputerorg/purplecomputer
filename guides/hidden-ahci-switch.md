# Hidden AHCI switch (Dell Inspiron 14 7490)

Some laptops ship with the storage controller in Intel RST "RAID On" mode, which hides an NVMe drive from Linux, and their setup screen has no AHCI choice to change it to. On the Inspiron 14 7490 the only other choice, "Disabled", turns the drive off. The firmware still has the AHCI setting: one byte of a setup variable that the setup screen does not show. The Purple Key can change that byte.

For laptops whose setup screen does offer AHCI, the parent changes it there (`[PURPLE-DELL-RAID-ON]` in `parent_menu.py`); nothing here applies.

## What the parent does

1. Install fails with no drive found. `install.sh` (`no_target_error`) recognises the model and BIOS version and prints `[PURPLE-AHCI-SWITCH]`; the Parent Menu shows the steps.
2. In BIOS setup: SATA Operation back to "RAID On" if it was changed, Secure Boot off.
3. Start from the Purple Key holding P and pick the line named after the laptop.
4. A result screen says the setting is changed. Enter restarts.
5. Start from the Key again and install. Secure Boot can go back on.

Windows will not start after step 3 until the setting is put back. To undo: start from the Key holding P, open "More options (for support)" and pick the line that ends "put the drive setting back (undo)". It is the same write with the two values swapped, shown on the same laptops, and it also needs Secure Boot off. It only helps before installing, since installing erases Windows.

## How it fits

- **Table:** `purple_ahci_switch_*` in `config/grub/purple-variants.cfg`: the model, the BIOS versions, and the arguments `STORE OFFSET EXPECT VALUE` for the change and for the undo. One model today; a second one needs the table to become per-model.
- **Menu entry:** `config/grub/purple-ahci-switch.cfg`, sourced only by the hold-P menu (`purple-menu.cfg`). It reads the model and BIOS version from SMBIOS and adds the entry on a match. With Secure Boot on, or if the program will not load, it shows how to turn Secure Boot off, because the next piece is unsigned.
- **The write:** `build-scripts/efi/purple-setvar.c`, a small UEFI program GRUB chainloads with the table's arguments. It finds the variable by name, changes the byte only if it holds `EXPECT`, writes the variable back with its own attributes, reads it back, shows the result and restarts on Enter. Every refusal says nothing was changed; a write it could not read back says so instead. `VALUE` already there counts as done. It is built by `build-scripts/efi/build.sh` (gnu-efi) during the remaster and lives at `/boot/grub/purple-setvar.efi` on the Key only.
- **Installer:** `no_target_error` matches the same table, and only while the drive is hidden: a remapped drive ("RAID On"), or no storage controller at all ("Disabled"). A listed model on an unlisted BIOS gets the plain error and the support message, never the "change RAID On to AHCI" steps it cannot follow. Once the switch is done, a missing drive is the ordinary "no internal disk" error.

## Why other laptops are unaffected

An ordinary start never reads the menu config or the program. The menu entry exists only for the listed model and BIOS versions, and the program refuses to write unless the byte holds the expected value. Everything else on the Key is as before.

## Where the numbers come from

`PchSetup` offset `0x44`, `1` = RAID, `0` = AHCI, from an owner's dump of the firmware's setup forms (Dell community thread "Inspiron 7490 BIOS: How to turn off intel RAID on", February 2020). Owners report the same write working from a patched GRUB (`setup_var PchSetup 0x44 0`) on BIOS 1.6.0, 1.11.0 and 1.25.0: github.com/foremind/Dell-Inspiron-7490-OpenCore (README and issues 3 and 4). The ArchWiki Laptop/Dell table links those steps. Only those three versions are listed; add one when someone confirms it.

## Not yet checked on a real 7490

- The write itself on Dell firmware. Our program makes the same firmware calls as the GRUB command owners used, but it is our code and has only run in QEMU.
- Whether holding P reaches the menu on this laptop.
- Whether Canonical's signed GRUB passes the arguments the way upstream GRUB does (`scripts/test-ahci-switch.sh` uses upstream).
- What the byte holds when SATA Operation is "Disabled"; the steps ask for "RAID On" first.
- Whether a BIOS update or "load defaults" puts it back to RAID.

## Testing

`scripts/test-ahci-switch.sh` (needs gnu-efi; an EFI GRUB for the last part): which faked laptops get the menu entry, what the program does to a variable under OVMF in each case, and the menu entry end to end. `tests/test_install_no_target.py` covers the installer side.

To rehearse a built Key in a VM (`guides/vm-install-rehearsal.md`), pose as the laptop with `-smbios type=1,product="Inspiron 7490" -smbios type=0,version=1.25.0` and create the variable first from the UEFI shell: `setvar PchSetup -guid 4570b7f1-ade8-4943-8dc3-406472842384 -bs -rt -nv =H<0x44 zero bytes>01000000`. The debug ISO shows the menu on every start. On the standard ISO, holding P only reaches GRUB through QEMU's built-in keyboard (leave out `usb-kbd` and send `sendkey p` several times a second from power-on). `-machine pc` has no AHCI controller, which is what the laptop looks like with SATA Operation set to Disabled.
