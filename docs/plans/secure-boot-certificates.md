# Secure Boot certificates on new laptops

**Status: Research.** Nothing here is built. It records what was measured in December 2026 so the next decision starts from facts. What ships today: `guides/secure-boot.md`.

## The three kinds of firmware

Purple's shim (Canonical's 15.8) carries one signature, under "Microsoft Corporation UEFI CA 2011". Microsoft stopped signing with that certificate on 2026-06-26 and now signs only with "Microsoft UEFI CA 2023". What a laptop's firmware trusts (its `db`) decides what starts with Secure Boot on:

| `db` holds | Purple Key today | A shim signed under both (Debian 13's) |
|---|---|---|
| The 2011 third-party certificate (older laptops, many new ones) | Starts | Starts |
| Only the 2023 third-party certificate | Refused | Starts |
| No third-party certificate, only Windows ones | Refused | Refused |

Read a laptop's list from Purple's terminal (Secure Boot off): `strings /sys/firmware/efi/efivars/db-* | grep -i "CA 20"`.

**Measured:** the bench HP 14-dq6012dx is the third kind. Its `db` holds "Windows UEFI CA 2023" and "Microsoft Windows Production PCA 2011" and nothing else. An HP 17-cp3401nr reported on Ubuntu's forum has the same list. No laptop of the second kind has been seen yet.

On the third kind nothing but Windows starts until Secure Boot is turned off. That is the documented step: purplecomputer.org/secure-boot.

## A boot chain for the second kind ("two doors")

Tested in QEMU with OVMF, Secure Boot on, `db` set to 2011 only, 2023 only, and both. Not tested on vendor firmware.

- Debian 13's `shim-signed` (shim 16.1) is signed under both certificates and starts on all three sets. Canonical has no such shim: 24.04 through the current development series still ship 15.8, and its next one will be 2023 only, which older laptops that never got the 2023 certificate would refuse.
- Debian's signed GRUB can chainload Ubuntu's shim. Where the 2011 certificate is trusted, that reaches Ubuntu's GRUB and signed kernel with lockdown on. Where it is not, the chainload fails cleanly ("bad shim signature") and GRUB can boot a Debian-signed kernel instead.
- Debian's signed GRUB has `smbios`, `regexp` and `cpuid` under lockdown, so the router works there.
- Running Debian's shim does not stop the Ubuntu-only chain from starting later on the same laptop (SBAT levels checked).
- With two EFI partitions, Ubuntu's chain on the first and Debian's on the second, OVMF starts the first where it can and falls through to the second where the first is refused. Laptops that work today would load the same files as now.
- casper works with Debian's 6.12 kernel: an initrd built for it inside Ubuntu 24.04 mounted the live system from the current ISO. The kernel package will not install through apt on 24.04 (it wants a newer `linux-base`), so a build would unpack it by hand.

So the structure, if a second-kind laptop turns up: keep the Ubuntu chain as it is, add a second EFI partition with Debian's shim and GRUB that tries Ubuntu's chain and otherwise boots a Debian-signed kernel as one more variant beside `-t2` and `-i386`. Open: whether vendor firmware falls through to a second partition, and sound on the N150 with Debian's kernels (6.12 has the graphics IDs that 6.8 lacks).

## Adding the certificate to the third kind

Microsoft publishes a signed update, `DBUpdate3P2023.bin` (github.com/microsoft/secureboot_objects), that appends "Microsoft UEFI CA 2023" to `db`. It is signed under "Microsoft Corporation KEK CA 2011", which the bench HP has.

In OVMF with the bench HP's `db` and KEK lists: Debian's shim was refused, the update was accepted when written to the `db` variable from Linux, and Debian's chain then started with Secure Boot on. The same file with one byte changed was refused.

Not pursued, and not for customers' laptops:

- Red Hat reports boot failures after `db` updates on HP and blocks them there (access.redhat.com/articles/7128933, not re-read for this note); fwupd applies them on HP only to models HP named as safe. Microsoft says not to force the update by hand, and Windows' own updater skips laptops without the 2011 third-party certificate.
- A change to `db` can make Windows ask for its BitLocker recovery key.
- It would have to run in Windows before the first start, where S mode or Smart App Control may block it.

Never tried on a real HP. If it ever is, check `dbDefault` for a 2023 certificate first; that is the group HP called safe.

## Dead ends

- A shim signed under both certificates from Canonical or from us: Microsoft no longer issues them.
- Our own Microsoft-signed shim: months of review and it would be 2023 only, so it gains nothing here over Debian's.
- Ubuntu's HWE kernel: gives signed sound where Ubuntu's shim already starts, and does nothing for a refused shim.
