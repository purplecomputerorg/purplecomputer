#!/usr/bin/env python3
"""Time Travel history on a built image in QEMU: the checks that depend on RAM size, the clock, power
cuts and the Key, which no test on a dev machine can make.

    just history-vm                       # every scenario on the newest build (about an hour)
    just history-vm run-size power-cut    # just these (--list names them all)
    just history-vm --iso FILE --out DIR --rounds 20

Needs KVM and an ISO built from a commit that has day-file history (just build). Each laptop is a QEMU
started from the ISO's own kernel with a root shell on the serial port (systemd.debug_shell=ttyS0), so
nothing is typed blind; an installed disk gets the same shell from a unit this script adds to it.
What each scenario stands for: docs/plans/time-travel-history.md, "In a VM, before shipping"."""

import argparse
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from purplecomputer.timeline import HISTORY_BUDGET, KEY_HISTORY_BUDGET  # noqa: E402

OUTPUT = Path("/opt/purple-installer/output")
MB = 1_000_000
RAM_SIZES = {64: ["2G", "1G", "768M"], 32: ["2G", "1G", "768M"]}      # 768M: the least a 32-bit laptop live boots with
# What "Start Purple normally" passes (config/grub/purple-menu.cfg), minus the consoles, plus the shell.
ARGS = ("quiet loglevel=0 systemd.show_status=false username=purple cloud-init=disabled systemd.mask=subiquity.service "
        "systemd.mask=snapd.service systemd.mask=snapd.socket systemd.mask=ssh.service systemd.mask=ssh.socket "
        "systemd.mask=udisks2.service systemd.mask=casper-md5check.service systemd.debug_shell=ttyS0")
PURPLE = "sudo -u purple env HOME=/home/purple"
CONFIG = "/home/purple/.config/purple"
SHELL_UNIT = """[Unit]
Description=Root shell on the serial port for scripts/history_vm.py (never in a shipped image)
[Service]
ExecStart=/bin/bash
StandardInput=tty
StandardOutput=tty
TTYPath=/dev/ttyS0
Restart=always
[Install]
WantedBy=sysinit.target
"""


def newest_iso() -> Path:
    isos = [p for p in OUTPUT.glob("purple-installer-*.iso") if ".debug." not in p.name and ".with-backup." not in p.name]
    if not isos:
        sys.exit(f"No ISO in {OUTPUT}: just build")
    return max(isos, key=lambda p: p.stat().st_mtime)


class Laptop:
    """One QEMU. `key`: the ISO (or a writable copy-on-write of it) in a USB port. `disk`: the internal drive.
    `live`: start from the Key's kernel; otherwise the firmware boots the disk."""

    def __init__(self, work: Path, iso: Path, *, bits=64, ram="2G", live=True, key: Path | None = None,
                 disk: Path | None = None, rtc: str | None = None, cpus=2, slow=False, extra: Path | None = None):
        self.work, self.iso, self.bits, self.live, self.key = work, iso, bits, live, key
        sockets = Path(tempfile.mkdtemp(prefix="hv-", dir=os.environ.get("XDG_RUNTIME_DIR", "/tmp")))   # socket paths must be short
        self.mon_path, self.serial_path = sockets / "mon", sockets / "serial"
        limit = ",throttling.bps-total=4000000" if slow else ""                  # an old USB 2 port or a tired disk
        cmd = ["qemu-system-x86_64", "-enable-kvm", "-machine", "q35", "-cpu", "host" if bits == 64 else "host,lm=off",
               "-smp", str(1 if slow else cpus), "-m", ram, "-display", "none", "-vga", "std", "-nic", "none",
               "-device", "qemu-xhci,id=xhci", "-monitor", f"unix:{self.mon_path},server,nowait",
               "-serial", f"unix:{self.serial_path},server,nowait", "-rtc", f"base={rtc or 'utc'}"]
        if key:
            cmd += ["-drive", f"if=none,id=keydrive,format={'qcow2' if key.suffix == '.qcow2' else 'raw'},file={key}"
                    f"{',readonly=on' if key == iso else ''}{limit}",
                    "-device", "usb-storage,id=key,drive=keydrive,bus=xhci.0,removable=on"]
        if disk:
            cmd += ["-drive", f"if=none,id=hd,format=qcow2,file={disk}{limit}", "-device", "ide-hd,drive=hd,bus=ide.0"]
        if extra:
            cmd += ["-drive", f"if=none,id=tools,format=raw,readonly=on,file={extra}", "-device", "usb-storage,drive=tools,bus=xhci.0"]
        if live:
            kernel, initrd = boot_files(iso, bits, work.parent)
            boot = "purple-live" if bits == 32 else "casper"
            cmd += ["-kernel", str(kernel), "-initrd", str(initrd), "-append", f"boot={boot} {ARGS} ---"]
        elif bits == 64:                                         # a 32-bit laptop starts its disk from legacy BIOS, QEMU's default
            fw = Path(os.path.realpath(shutil.which("qemu-system-x86_64"))).parent.parent / "share/qemu"
            nvram = work.parent / f"{disk.stem}-vars.fd"
            if not nvram.exists():
                shutil.copy(fw / "edk2-i386-vars.fd", nvram)
                nvram.chmod(0o644)
            cmd += ["-drive", f"if=pflash,format=raw,readonly=on,file={fw / 'edk2-x86_64-code.fd'}",
                    "-drive", f"if=pflash,format=raw,file={nvram}"]
        if slow and shutil.which("systemd-run"):
            cmd = ["systemd-run", "--user", "--scope", "--quiet", "-p", "CPUQuota=30%", *cmd]
        self.started = time.time()
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(work / "qemu.log", "ab"), start_new_session=True)
        self.serial = self._connect(self.serial_path)
        self.buf = b""

    def _connect(self, path: Path) -> socket.socket:
        for _ in range(100):
            if self.proc.poll() is not None:
                raise RuntimeError(f"QEMU did not start: {(self.work / 'qemu.log').read_text()[-600:]}")
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(str(path))
                return s
            except OSError:
                time.sleep(0.1)
        raise RuntimeError(f"no socket at {path}")

    def mon(self, command: str) -> str:
        s = self._connect(self.mon_path)
        s.settimeout(5)
        s.sendall(command.encode() + b"\n")
        time.sleep(0.2)
        out = b""
        try:
            while chunk := s.recv(65536):
                out += chunk
                if out.count(b"(qemu)") >= 2:
                    break
        except OSError:
            pass
        s.close()
        return out.decode(errors="replace")

    def _read_until(self, marker: bytes, timeout: float) -> bytes:
        end = time.time() + timeout
        while marker not in self.buf:
            self.serial.settimeout(max(0.1, end - time.time()))
            try:
                chunk = self.serial.recv(65536)
            except OSError:
                chunk = b""
            if time.time() > end or (not chunk and self.proc.poll() is not None):
                raise TimeoutError(f"no {marker!r} from the laptop in {timeout:.0f}s; it last said: {self.buf[-400:]!r}")
            self.buf += chunk
        out, _, self.buf = self.buf.partition(marker)
        return out

    def wait_shell(self, timeout=420) -> float:
        """Seconds from power-on until the root shell answers."""
        end = time.time() + timeout
        while True:
            self.serial.sendall(b"\x03\necho SHELL''UP\n")              # Ctrl-C: boot noise can leave bash mid-quote
            try:
                self._read_until(b"SHELLUP", 5)
                break
            except TimeoutError:
                if time.time() > end or self.proc.poll() is not None:
                    raise
        up = time.time() - self.started
        time.sleep(1)
        # No line editing: nothing sent later is treated as a Tab or an arrow key.
        self.serial.sendall(b"\nexec env TERM=dumb PS1= PS2= bash --norc --noprofile --noediting\n")
        time.sleep(1)
        self.serial.sendall(b"stty -echo\n")
        time.sleep(0.5)
        self.sh("true")
        return up

    def sh(self, command: str, timeout=120, check=True) -> str:
        tag = f"DONE{random.randrange(10**9)}"
        self.buf = b""
        self.serial.sendall(f"echo {tag}''@; {{ {command}\n}} 2>&1; echo {tag}''=$?=\n".encode())
        self._read_until(f"{tag}@".encode(), 20)
        out = self._read_until(f"{tag}=".encode(), timeout).decode(errors="replace").replace("\r", "")
        code = int(self._read_until(b"=", 5))
        if check and code:
            raise RuntimeError(f"`{command[:200]}` failed ({code}) on the laptop: {out[-800:]}")
        return out.strip()

    def py(self, code: str, timeout=300, user=True) -> str:
        """Python on the laptop with Purple's own interpreter and package, as the purple user."""
        return self.sh(f"cd /opt/purple && {PURPLE if user else ''} python3 - <<'PYEOF'\n{code}\nPYEOF", timeout)

    def wait_purple(self, timeout=420) -> float:
        """Seconds from power-on until Purple has drawn its first frame."""
        self.wait_shell(timeout)
        self.sh(f"timeout {timeout} sh -c 'until grep -qs \"first render reached\" /tmp/purple-boot.log; do sleep 1; done'", timeout + 10)
        return time.time() - self.started

    def keys(self, keys: list, pause=0.15) -> None:
        s = self._connect(self.mon_path)
        for key in keys:
            s.sendall(f"sendkey {key}\n".encode())
            time.sleep(pause)
        s.close()

    def shot(self, path: Path) -> Path:
        self.mon(f"screendump {path} -f png")
        return path

    def off(self) -> None:
        """A clean shutdown, so everything written reaches the disk."""
        try:
            self.sh("sync; systemctl poweroff --force --force &", check=False, timeout=20)
            self.proc.wait(60)
        except (TimeoutError, subprocess.TimeoutExpired, OSError):
            pass
        self.cut()

    def cut(self) -> None:
        """Pull the plug."""
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        self.serial.close()
        shutil.rmtree(self.mon_path.parent, ignore_errors=True)


def boot_files(iso: Path, bits: int, cache: Path) -> tuple:
    suffix = "-i386" if bits == 32 else ""
    files = [cache / f"vmlinuz{suffix}", cache / f"initrd{suffix}"]
    if not all(f.exists() for f in files):
        extract = [arg for f in files for arg in ("-extract", f"/casper/{f.name}", str(f))]
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), *extract], check=True, capture_output=True)
        for f in files:
            f.chmod(0o644)
    return files


class Bench:
    """A scratch folder of disks and Keys for one run, and the pass or fail lines."""

    def __init__(self, iso: Path, out: Path, rounds: int):
        self.iso, self.out, self.rounds, self.results, self.n = iso, out, rounds, [], 0
        out.mkdir(parents=True, exist_ok=True)

    def laptop(self, **kw) -> Laptop:
        self.n += 1
        work = self.out / f"vm{self.n:03}"
        work.mkdir(exist_ok=True)
        return Laptop(work, self.iso, **kw)

    def expect(self, ok, what: str) -> bool:
        self.results.append((bool(ok), what))
        print(f"  {'ok  ' if ok else 'FAIL'} {what}", flush=True)
        return bool(ok)

    def key(self, name: str) -> Path:
        """A Purple Key that can be written to, without copying the ISO."""
        path = self.out / f"{name}.qcow2"
        path.unlink(missing_ok=True)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", str(self.iso), "-F", "raw", str(path)], check=True)
        return path

    def disk(self, name: str) -> Path:
        path = self.out / f"{name}.qcow2"
        path.unlink(missing_ok=True)
        (self.out / f"{name}-vars.fd").unlink(missing_ok=True)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", str(path), "32G"], check=True)
        return path

    def installed(self, name: str, bits=64) -> Path:
        """A disk with Purple freshly installed from the Key, plus the serial shell."""
        disk = self.disk(name)
        vm = self.laptop(bits=bits, key=self.iso, disk=disk)
        try:
            vm.wait_purple()
            install(vm)
        finally:
            vm.off()
        return disk


def install(vm: Laptop, keep=False, timeout=1800) -> None:
    """What the parent menu's Install does (parent_menu.install_env), then the shell unit onto the new disk."""
    payload = vm.sh("cat /run/purple-live.conf 2>/dev/null | sed -n 's/^PURPLE_PAYLOAD_DIR=//p'") or "/cdrom/purple"
    env = (f"TERM=linux PURPLE_PAYLOAD_DIR={payload} PURPLE_COMPUTER_NAME='VM Laptop' PURPLE_LIVE_AUDIO_OK=0 "
           f"PURPLE_LIVE_SETTINGS={CONFIG}/settings.json PURPLE_LIVE_CONFIG={CONFIG}")
    if keep:
        found = vm.sh("bash /cdrom/purple/install.sh --probe", timeout=300)
        if "[PURPLE-FOUND]" not in found:
            raise RuntimeError(f"the probe did not find the old Purple's work: {found}")
        env += " PURPLE_KEEP_DIR=/run/purple-keep"
    vm.sh(f"{env} bash /cdrom/purple/install.sh >/tmp/install.out 2>&1 || {{ tail -30 /tmp/install.out; false; }}", timeout)
    unit = shlex.quote(SHELL_UNIT)
    vm.sh("mkdir -p /mnt/new && mount \"$(lsblk -lnpo NAME,TYPE | awk '$2==\"part\" && $1 !~ /sd[b-z]/' | sed -n 2p | cut -d' ' -f1)\" /mnt/new"
          f" && printf %s {unit} > /mnt/new/etc/systemd/system/history-vm-shell.service"
          " && mkdir -p /mnt/new/etc/systemd/system/sysinit.target.wants"
          " && ln -sf ../history-vm-shell.service /mnt/new/etc/systemd/system/sysinit.target.wants/"
          " && ln -sf /dev/null /mnt/new/etc/systemd/system/serial-getty@ttyS0.service"      # its login prompt would take the port
          " && umount /mnt/new && sync")


# --- what runs on the laptop -----------------------------------------------------

ROOMS = """
import json, sys
from purplecomputer.timeline import RoomTimeline, day_files, timeline_dir
out = {}
for folder in sorted(p for p in timeline_dir().iterdir() if p.is_dir()):
    tl = RoomTimeline(folder.name)
    tl.load()
    n = len(tl)
    days = [RoomTimeline(folder.name, f) for f in day_files(folder)]
    for day in days:
        day.load()
    out[folder.name] = {"files": [f.name for f in day_files(folder)], "steps": sum(map(len, days)), "tip": bool(tl.tip()),
                        "first": bool(tl.state_at(0)) if n else False,
                        "bytes": sum(f.stat().st_size for f in day_files(folder)[:-1])}
print("ROOMS=" + json.dumps(out))
"""

SEED = """
import os, random, sys, time
from purplecomputer.timeline import _counter, _day_of, day_files, timeline_dir
days, each = {days}, {each}
folder = timeline_dir() / "art"
folder.mkdir(parents=True, exist_ok=True)
after = max(map(_counter, day_files(folder)), default=0)
rnd, now = random.Random(7), time.time()
for n in range(1, days + 1):
    lines, size, cells = [], 0, {{}}
    while size < each:                       # steps like Art's, with colors random enough to compress about as play does
        cells[f"c:{{rnd.randrange(70)}},{{rnd.randrange(30)}}"] = ["x", "#%06x" % rnd.randrange(1 << 24), "#%06x" % rnd.randrange(1 << 24), 1]
        step = {{"s": dict(cells, grid=[70, 30]), "t": int(now - (days + 1 - n) * 86400 + len(lines))}} if not lines or len(lines) % 60 == 0 \\
            else {{"d": dict(list(cells.items())[-1:]), "r": [], "t": int(now - (days + 1 - n) * 86400 + len(lines))}}
        lines.append(__import__("json").dumps(step, separators=(",", ":")))
        size += len(lines[-1]) + 1
    (folder / f"{{after + n:04d}}-{{_day_of(now - (days + 1 - n) * 86400)}}.jsonl").write_text("\\n".join(lines) + "\\n")
print("seeded", days, "days of", each)
"""


def rooms(vm: Laptop) -> dict:
    out = vm.py(ROOMS)
    return json.loads(re.search(r"ROOMS=(.*)", out)[1])


def paint(vm: Laptop, seconds: float, rnd: random.Random) -> None:
    """A kid in Art: Escape then 1 picks the room (tests/real_purple.py), then keys and arrows."""
    vm.keys(["esc", "1"], pause=0.6)
    end = time.time() + seconds
    while time.time() < end:
        vm.keys([rnd.choice("asdfghjkl"), rnd.choice(["right", "right", "down", "left", "up"])], pause=0.05)


def manifest(vm: Laptop, folder: str) -> str:
    return vm.sh(f"cd {folder} && find . -type f \\( -path './timeline/*' -o -path './saves/*' \\) -print0 | sort -z | xargs -0 sha256sum | sha256sum; "
                 f"find {folder}/timeline {folder}/saves -type f | wc -l", timeout=300)


# --- scenarios ---------------------------------------------------------------------

def run_size(b: Bench) -> None:
    """/run is a tenth of RAM on both images, the figure the history budgets were sized against."""
    for bits, sizes in RAM_SIZES.items():
        for ram in sizes:
            vm = b.laptop(bits=bits, ram=ram, key=b.iso)
            try:
                vm.wait_shell()
                total = int(vm.sh("awk '/MemTotal/ {print $2}' /proc/meminfo")) * 1024
                run = int(vm.sh("df -B1 --output=size /run | tail -1"))
                live = "boot=" in vm.sh("cat /proc/cmdline") and vm.sh("ls /opt/purple >/dev/null 2>&1 && echo yes", check=False) == "yes"
                b.expect(live, f"{bits}-bit, {ram} RAM: a live session started")
                b.expect(0.08 * total <= run, f"{bits}-bit, {ram} RAM: /run is {run / MB:.0f} MB of {total / MB:.0f} MB ({run / total:.0%})")
                need = HISTORY_BUDGET + 5 * 2 * MB
                b.expect(need <= run * 0.75, f"{bits}-bit, {ram} RAM: history at its budget ({need / MB:.0f} MB) leaves a quarter of /run free")
            finally:
                vm.cut()


def reinstall_keep(b: Bench) -> None:
    """Updating with "keep" carries history at its budget and a pile of saves through /run, on the least RAM."""
    for bits in (64, 32):
        ram = RAM_SIZES[bits][-1]
        disk = b.installed(f"keep{bits}", bits)
        vm = b.laptop(bits=bits, live=False, disk=disk)
        try:
            vm.wait_purple()
            vm.py(SEED.format(days=56, each=2 * MB), timeout=900)       # more than the budget once compressed: tidy trims to it
            vm.py("from purplecomputer.timeline import tidy, HISTORY_BUDGET; tidy(HISTORY_BUDGET)", timeout=600)
            vm.sh(f"{PURPLE} sh -c 'mkdir -p {CONFIG}/saves/art && for i in $(seq 40); do head -c 250000 /dev/urandom > {CONFIG}/saves/art/$i-x.json; done'")
            before, size = manifest(vm, CONFIG), int(vm.sh(f"du -sb {CONFIG} | cut -f1"))
        finally:
            vm.off()
        vm = b.laptop(bits=bits, ram=ram, key=b.iso, disk=disk)
        try:
            vm.wait_purple()
            install(vm, keep=True)
        except (RuntimeError, TimeoutError) as e:
            b.expect(False, f"{bits}-bit, {ram} RAM: update keeping {size / MB:.0f} MB of work: {e}")
            continue
        finally:
            vm.off()
        vm = b.laptop(bits=bits, live=False, disk=disk)
        try:
            vm.wait_purple()
            b.expect(manifest(vm, CONFIG) == before, f"{bits}-bit, {ram} RAM: all {size / MB:.0f} MB of history and saves arrived on the new install, byte for byte")
            b.expect(all(r["tip"] for r in rooms(vm).values()), f"{bits}-bit: the rooms open on what was kept")
        finally:
            vm.off()


def power_cut(b: Bench) -> None:
    """The plug pulled mid-stroke, again and again: the room opens and its history still reads."""
    disk, rnd, most = b.installed("cut"), random.Random(11), 0
    for n in range(1, b.rounds + 1):
        vm = b.laptop(live=False, disk=disk)
        try:
            vm.wait_purple()
            if n > 1:
                art = rooms(vm).get("art", {})
                ok = art.get("tip") and art.get("first") and art.get("steps", 0) >= most * 0.5
                b.expect(ok, f"cut {n - 1}: Art opens with {art.get('steps')} steps back to the first ({len(art.get('files', []))} files)")
                most = max(most, art.get("steps", 0))
            paint(vm, rnd.choice([4, 8, 15, 35, 50]), rnd)       # long ones outlast the kernel's 30s before it writes
        finally:
            vm.cut()
    vm = b.laptop(live=False, disk=disk)
    try:
        vm.wait_purple()
        bad = vm.sh(f"find {CONFIG}/timeline -name '*.tmp*' | wc -l")
        time.sleep(20)                                           # tidy has had its turn
        b.expect(vm.sh(f"find {CONFIG}/timeline -name '*.tmp*' | wc -l") == "0", f"leftovers from the cuts are cleared ({bad} at start)")
        vm.shot(b.out / "power-cut-last.png")
    finally:
        vm.off()


def key_pull(b: Bench) -> None:
    """The Key pulled while a save is being written: the next start has the last whole copy."""
    key, rnd, kept = b.key("pull"), random.Random(5), None
    for n in range(1, b.rounds + 1):
        vm = b.laptop(key=key)
        try:
            vm.wait_purple()
            art = rooms(vm).get("art", {}) if n > 1 else {}
            if n > 1:
                b.expect(art.get("tip") and art.get("steps", 0) >= kept, f"pull {n - 1}: the Key gave back {art.get('steps')} steps (it had {kept} whole)")
            paint(vm, 6, rnd)
            time.sleep(1)
            vm.sh("purple-key-save --write", timeout=120)        # one whole save, then a torn one
            kept = rooms(vm)["art"]["steps"]
            paint(vm, 4, rnd)
            vm.sh("(purple-key-save --write >/dev/null 2>&1 &)")
            time.sleep(rnd.uniform(0.0, 0.15))                   # a save takes about a tenth of a second
            vm.mon("device_del key")
            time.sleep(1)
        finally:
            vm.cut()


def dead_clock(b: Bench) -> None:
    """A laptop whose clock battery died: boots dated out of order keep their order of play."""
    disk, rnd, seen = b.installed("clock"), random.Random(3), []
    for rtc in ("2015-01-01", None, "2015-01-02"):
        vm = b.laptop(live=False, disk=disk, rtc=rtc)
        try:
            vm.wait_purple()
            paint(vm, 8, rnd)
            time.sleep(2)
            art = rooms(vm)["art"]
            seen.append((vm.sh("date +%F"), art["files"], art["steps"]))
        finally:
            vm.off()
    (_, _, s1), (_, f2, s2), (d3, f3, s3) = seen
    counters = [int(f.split("-")[0]) for f in f3]
    b.expect(len(f3) >= 3 and counters == sorted(counters), f"three boots dated {[d for d, _, _ in seen]} left day files in play order: {f3}")
    b.expect(s1 < s2 < s3, f"every boot's steps are still there ({s1}, {s2}, {s3})")
    stems = lambda files: {f.split(".")[0] for f in files}
    b.expect(stems(f2) <= stems(f3), "going back to the old date removed nothing recent")


def key_fill(b: Bench) -> None:
    """A Key holding three times its history budget: the next start trims the oldest days and the save still fits."""
    key = b.key("fill")
    vm = b.laptop(key=key, slow=True)
    try:
        vm.wait_purple(900)
        vm.py(SEED.format(days=12, each=MB * 4))
        vm.sh("purple-key-save --write", timeout=600)
    finally:
        vm.off()
    vm = b.laptop(key=key, slow=True)
    try:
        vm.wait_purple(900)
        vm.sh(f"timeout 300 sh -c 'while ls {CONFIG}/timeline/art/*.jsonl 2>/dev/null | sed 1d | grep -q .; do sleep 2; done'", timeout=320, check=False)
        time.sleep(15)
        art = rooms(vm)["art"]
        b.expect(art["bytes"] <= KEY_HISTORY_BUDGET, f"finished days on the Key are {art['bytes'] / MB:.1f} MB, within its {KEY_HISTORY_BUDGET / MB:.0f} MB")
        b.expect(art["tip"] and art["files"][-1].startswith("0012"), f"the newest day is kept ({art['files'][-1]})")
        start = time.time()
        code = vm.sh("purple-key-save --write; echo code=$?", timeout=600)
        b.expect("code=0" in code, f"a save at the budget fits the Key and took {time.time() - start:.1f}s on a slow port ({code[-40:]})")
    finally:
        vm.off()
    vm = b.laptop(key=key)
    try:
        vm.wait_purple()
        b.expect(rooms(vm).get("art", {}).get("tip"), "the trimmed history comes back on the next start")
    finally:
        vm.cut()


def slow_start(b: Bench) -> None:
    """One slow CPU and a slow disk, with four big days waiting to be compressed: starting up is no slower."""
    disk, took = b.installed("slow"), {}
    for label in ("nothing to tidy", "four 10 MB days to compress"):
        vm = b.laptop(live=False, disk=disk, slow=True)
        try:
            took[label] = vm.wait_purple(1200)
            if label == "nothing to tidy":
                vm.py(SEED.format(days=4, each=10 * MB), timeout=900)
                finished = vm.sh(f"cd {CONFIG}/timeline/art && ls *.jsonl | sed \\$d").split()   # all but the newest
            else:
                rnd, start = random.Random(2), time.time()
                paint(vm, 5, rnd)
                vm.shot(b.out / "slow-start-painting.png")
                done = vm.sh(f"timeout 600 sh -c 'cd {CONFIG}/timeline/art; while ls {' '.join(finished)} 2>/dev/null | grep -q .; do sleep 1; done' && echo waited", timeout=620)
                b.expect("waited" in done and rooms(vm)["art"]["tip"], f"the days were compressed behind play in {time.time() - start:.0f}s more")
        finally:
            vm.off()
    quiet, busy = took.values()
    b.expect(busy <= quiet * 1.25 + 10, f"Purple's first frame came in {busy:.0f}s with days to compress, {quiet:.0f}s without")


def bench_guest(b: Bench) -> None:
    """scripts/bench_history.py on the shipped Python and libraries, both images."""
    tools = b.out / "tools.img"
    tools.unlink(missing_ok=True)
    subprocess.run(["mkfs.fat", "-C", "-n", "TOOLS", str(tools), "8192"], check=True, capture_output=True)
    subprocess.run(["mmd", "-i", str(tools), "::/scripts"], check=True)
    subprocess.run(["mcopy", "-i", str(tools), str(ROOT / "scripts/bench_history.py"), str(ROOT / "scripts/purple-key-save.py"), str(ROOT / "scripts/purple-stick-log.py"), "::/scripts/"], check=True)
    for bits in (64, 32):
        vm = b.laptop(bits=bits, key=b.iso, extra=tools)
        try:
            vm.wait_purple()
            vm.sh("mkdir -p /mnt/tools && mount -o ro LABEL=TOOLS /mnt/tools")
            out = vm.sh(f"cd /tmp && {PURPLE} PYTHONPATH=/opt/purple TMPDIR=/tmp python3 /mnt/tools/scripts/bench_history.py "
                        "--only sizes --only opening --only tidying --only hold --only frames-one-cpu --json -", timeout=1800)
            rows = json.loads(out[out.index("{"):])
            (b.out / f"bench-{bits}.json").write_text(json.dumps(rows, indent=1))
            for name, value in rows.items():
                print(f"    {name:<62}{value:10.2f}")
            b.expect(rows["open a room, newest day 10 MB (ms)"] < 1000 and rows["tidy with nothing to do (ms)"] < 100,
                     f"{bits}-bit image: rooms open fast on its own Python (numbers in {b.out}/bench-{bits}.json)")
        except (RuntimeError, TimeoutError, ValueError) as e:
            b.expect(False, f"{bits}-bit image: the bench ran: {e}")
        finally:
            vm.cut()


SCENARIOS = {"run-size": run_size, "reinstall-keep": reinstall_keep, "power-cut": power_cut, "key-pull": key_pull,
             "dead-clock": dead_clock, "key-fill": key_fill, "slow-start": slow_start, "bench-guest": bench_guest}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("scenarios", nargs="*", metavar="SCENARIO", help="default: all of them")
    ap.add_argument("--list", action="store_true", help="name the scenarios and stop")
    ap.add_argument("--iso", type=Path, help="default: the newest standard ISO in /opt/purple-installer/output")
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("TMPDIR", tempfile.gettempdir())) / "purple-history-vm")
    ap.add_argument("--rounds", type=int, default=8, help="power cuts and Key pulls to make (default 8)")
    args = ap.parse_args()
    if args.list:
        for name, fn in SCENARIOS.items():
            print(f"{name:<16}{fn.__doc__}")
        return 0
    unknown = set(args.scenarios) - set(SCENARIOS)
    if unknown:
        ap.error(f"no scenario named {', '.join(sorted(unknown))}; --list names them")
    iso = args.iso or newest_iso()
    digest = hashlib.sha256(str(iso).encode()).hexdigest()[:8]
    b = Bench(iso, args.out / digest, args.rounds)
    print(f"history-vm: {iso.name}; disks, screens and logs in {b.out}")
    for name in args.scenarios or SCENARIOS:
        print(f"{name}: {SCENARIOS[name].__doc__}", flush=True)
        try:
            SCENARIOS[name](b)
        except Exception as e:  # noqa: BLE001  one laptop that will not start should not hide the other scenarios
            b.expect(False, f"{name} could not finish: {type(e).__name__}: {str(e)[:600]}")
    failed = [what for ok, what in b.results if not ok]
    print(f"history-vm: {len(b.results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
