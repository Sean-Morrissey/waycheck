#!/usr/bin/env python3
"""waycheck - boot a real Wayland desktop from a config, with no GPU, and say what broke.

    waycheck.py run waycheck.toml [--out DIR] [--date YYYY/MM/DD] [--keep]

It starts a throwaway Arch Linux VM (QEMU, software rendering, no display),
installs the packages the config asks for (today's, or the Arch archive as of
--date), copies the desktop config in, logs a user into Hyprland on the VM's
screen, and runs the checks. Clicks and screenshots go through the VM's own
mouse and monitor (QMP), so they exercise what a person at the machine would.

Python standard library only. Needs qemu-system-x86_64, qemu-img, ssh, and one
of xorriso / genisoimage / mkisofs on the host.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("WAYCHECK_CACHE", Path.home() / ".cache" / "waycheck"))
IMAGES_URL = os.environ.get("WAYCHECK_IMAGES_URL", "https://geo.mirror.pkgbuild.com/images")
USER = "tester"
BASE_PACKAGES = ["mesa", "jq", "ttf-dejavu"]


def log(msg):
    print(f"[waycheck] {msg}", flush=True)


def die(msg):
    log(f"error: {msg}")
    sys.exit(2)


# ── QMP: the VM's mouse and monitor ─────────────────────────────────────────
class QMP:
    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(str(path))
        self.f = self.sock.makefile("rw")
        self._read()                       # greeting
        self.cmd("qmp_capabilities")

    def _read(self):
        while True:
            line = self.f.readline()
            if not line:
                raise RuntimeError("QMP connection closed")
            msg = json.loads(line)
            if "event" not in msg:
                return msg

    def cmd(self, name, **args):
        self.f.write(json.dumps({"execute": name, "arguments": args}) + "\n")
        self.f.flush()
        msg = self._read()
        if "error" in msg:
            raise RuntimeError(f"QMP {name}: {msg['error']}")
        return msg.get("return")

    def move(self, x, y, width, height):
        ax = int(x * 32767 / max(width - 1, 1))
        ay = int(y * 32767 / max(height - 1, 1))
        self.cmd("input-send-event", events=[
            {"type": "abs", "data": {"axis": "x", "value": ax}},
            {"type": "abs", "data": {"axis": "y", "value": ay}},
        ])

    def click(self, x, y, width, height):
        self.move(x, y, width, height)
        time.sleep(0.15)
        for down in (True, False):
            self.cmd("input-send-event", events=[
                {"type": "btn", "data": {"down": down, "button": "left"}}])
            time.sleep(0.08)

    def screenshot(self, path):
        self.cmd("screendump", filename=str(path), format="png")


# ── the VM ──────────────────────────────────────────────────────────────────
class VM:
    def __init__(self, work):
        self.work = work
        self.key = work / "id_ed25519"
        self.port = None
        self.qmp = None

    def base_image(self, date):
        """The Arch cloud image to boot: today's, or the one published closest before `date`.

        Rolling a current image back months breaks on library transitions, so a
        dated run starts from an image of that time. The mirror keeps roughly
        three months of them; older dates fall back to the oldest one kept.
        """
        override = os.environ.get("WAYCHECK_IMAGE")
        if override:
            return Path(override)
        CACHE.mkdir(parents=True, exist_ok=True)
        folder, name = "latest", "Arch-Linux-x86_64-cloudimg.qcow2"
        if date:
            want = date.replace("/", "")
            index = urllib.request.urlopen(IMAGES_URL + "/", timeout=60).read().decode()
            versions = sorted(set(re.findall(r'href="v(\d{8}\.\d+)/"', index)))
            if not versions:
                die(f"no dated images listed at {IMAGES_URL}")
            older = [v for v in versions if v[:8] <= want]
            pick = older[-1] if older else versions[0]
            if not older:
                log(f"no image as old as {date} is published; starting from {pick} and rolling back")
            folder, name = f"v{pick}", f"Arch-Linux-x86_64-cloudimg-{pick}.qcow2"
        img = CACHE / name
        if not img.exists():
            url = f"{IMAGES_URL}/{folder}/{name}"
            log(f"downloading {url}")
            tmp = img.with_suffix(".part")
            urllib.request.urlretrieve(url, tmp)
            expected = urllib.request.urlopen(url + ".SHA256", timeout=60).read().decode().split()[0]
            digest = hashlib.sha256()
            with open(tmp, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                tmp.unlink()
                die(f"checksum mismatch for {url}")
            tmp.rename(img)
        return img

    def start(self, memory, cpus, date=""):
        base = self.base_image(date)
        disk = self.work / "disk.qcow2"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                        "-b", str(base.resolve()), str(disk), "20G"], check=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)],
                       check=True)
        pub = self.key.with_suffix(".pub").read_text().strip()
        seed = self.work / "seed"
        seed.mkdir()
        (seed / "meta-data").write_text("instance-id: waycheck\nlocal-hostname: waycheck\n")
        (seed / "user-data").write_text(
            "#cloud-config\n"
            "users:\n"
            f"  - name: {USER}\n"
            "    sudo: ALL=(ALL) NOPASSWD:ALL\n"
            "    shell: /bin/bash\n"
            "    lock_passwd: true\n"
            "    ssh_authorized_keys:\n"
            f"      - {pub}\n")
        iso = self.work / "seed.iso"
        for tool in ("xorriso", "genisoimage", "mkisofs"):
            if shutil.which(tool):
                head = [tool, "-as", "mkisofs"] if tool == "xorriso" else [tool]
                subprocess.run(head + ["-output", str(iso), "-volid", "cidata", "-joliet",
                                       "-rock", str(seed / "user-data"), str(seed / "meta-data")],
                               check=True, capture_output=True)
                break
        else:
            die("need xorriso, genisoimage or mkisofs to build the cloud-init seed")

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        accel = ["-enable-kvm", "-cpu", "host"] if os.access("/dev/kvm", os.R_OK | os.W_OK) \
            else ["-cpu", "max"]
        if accel[0] != "-enable-kvm":
            log("no usable /dev/kvm: falling back to emulation, this will be slow")
        qmp_path = self.work / "qmp.sock"
        subprocess.run([
            "qemu-system-x86_64", *accel, "-machine", "q35",
            "-smp", str(cpus), "-m", str(memory),
            "-drive", f"file={disk},if=virtio,cache=unsafe",
            "-drive", f"file={iso},media=cdrom,readonly=on",
            "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{self.port}-:22",
            "-device", "virtio-net-pci,netdev=n0",
            # a plain 2D display adapter: no GPU on the host is needed or used
            "-display", "none", "-vga", "none", "-device", "virtio-gpu-pci",
            "-device", "virtio-keyboard-pci",
            "-device", "qemu-xhci", "-device", "usb-tablet",
            "-qmp", f"unix:{qmp_path},server=on,wait=off",
            "-serial", f"file:{self.work / 'serial.log'}",
            "-pidfile", str(self.work / "vm.pid"), "-daemonize",
        ], check=True)
        self.qmp = QMP(qmp_path)
        log(f"VM started (ssh port {self.port}); waiting for it to boot")
        deadline = time.time() + 600
        while time.time() < deadline:
            if self.sh("true", check=False, timeout=15).returncode == 0:
                self.sh("cloud-init status --wait >/dev/null 2>&1 || true", check=False, timeout=600)
                return
            time.sleep(3)
        die("the VM never answered on ssh; see serial.log")

    def _ssh(self):
        return ["ssh", "-i", str(self.key), "-p", str(self.port),
                "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes",
                "-o", f"ControlPath={self.work / 'ssh.ctl'}", "-o", "ControlMaster=auto",
                "-o", "ControlPersist=120", f"{USER}@127.0.0.1"]

    def sh(self, script, check=True, timeout=1800, stream=False):
        """Run a bash script in the guest as the test user."""
        p = subprocess.run(self._ssh() + ["bash -s"], input=script, text=True,
                           capture_output=not stream, timeout=timeout)
        if check and p.returncode != 0:
            if not stream:
                sys.stderr.write((p.stdout or "") + (p.stderr or ""))
            die(f"a step inside the VM failed (exit {p.returncode})")
        return p

    def session(self, script, timeout=120):
        """Run a script with the desktop session's environment (hyprctl works)."""
        return self.sh(SESSION_ENV + script, check=False, timeout=timeout)

    def push(self, src, dest):
        tar = subprocess.Popen(["tar", "-C", str(src), "-cf", "-", "."], stdout=subprocess.PIPE)
        subprocess.run(self._ssh() + [f"mkdir -p {shlex.quote(dest)} && tar -C {shlex.quote(dest)} -xf -"],
                       stdin=tar.stdout, check=True)
        tar.wait()

    def stop(self):
        pid = self.work / "vm.pid"
        if pid.exists():
            try:
                os.kill(int(pid.read_text()), 15)
            except (ProcessLookupError, ValueError):
                pass
        time.sleep(1)
        for name in ("disk.qcow2", "seed.iso", "id_ed25519", "id_ed25519.pub"):
            (self.work / name).unlink(missing_ok=True)       # the disk is gigabytes


SESSION_ENV = r"""
export XDG_RUNTIME_DIR=/run/user/$(id -u)
export HYPRLAND_INSTANCE_SIGNATURE=$(ls -t "$XDG_RUNTIME_DIR/hypr" 2>/dev/null | head -1)
export WAYLAND_DISPLAY=$(ls "$XDG_RUNTIME_DIR" 2>/dev/null | grep -E '^wayland-[0-9]+$' | head -1)
"""

PROVISION = r"""
set -eu
sudo systemctl disable --now reflector.service reflector.timer >/dev/null 2>&1 || true
if [ -n "$DATE" ]; then
    echo "Server=https://archive.archlinux.org/repos/$DATE/\$repo/os/\$arch" | sudo tee /etc/pacman.d/mirrorlist >/dev/null
    sudo pacman -Syyuu --noconfirm --ignore linux
else
    sudo pacman -Sy --noconfirm --needed archlinux-keyring
    sudo pacman -Su --noconfirm --ignore linux
fi
sudo pacman -S --noconfirm --needed $PACKAGES
"""

START_SESSION = r"""
set -eu
sudo systemctl stop getty@tty1.service >/dev/null 2>&1 || true
sudo systemd-run --quiet --unit=waycheck-session --uid=$(id -u) --gid=$(id -g) \
    -p PAMName=login -p TTYPath=/dev/tty1 -p StandardInput=tty \
    -p StandardOutput=journal -p StandardError=journal \
    -E XDG_SESSION_TYPE=wayland -E XDG_CURRENT_DESKTOP=Hyprland \
    $SESSION_COMMAND
"""


# ── checks ──────────────────────────────────────────────────────────────────
def wait_for(fn, seconds, every=1.0):
    deadline = time.time() + seconds
    while True:
        value = fn()
        if value:
            return value
        if time.time() > deadline:
            return None
        time.sleep(every)


def hyprjson(vm, what):
    p = vm.session(f"hyprctl -j {what}")
    try:
        return json.loads(p.stdout)
    except (json.JSONDecodeError, TypeError):
        return None


def find_layer(vm, namespace):
    data = hyprjson(vm, "layers") or {}
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("namespace") == namespace:
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    return found[0] if found else None


def check_layer(vm, c, out):
    ns = c["namespace"]
    layer = wait_for(lambda: find_layer(vm, ns), c.get("timeout", 30))
    if layer:
        return True, f"'{ns}' is on screen at {layer.get('x')},{layer.get('y')} {layer.get('w')}x{layer.get('h')}"
    return False, f"no layer surface named '{ns}' appeared"


def check_config_errors(vm, c, out):
    text = (vm.session("hyprctl configerrors").stdout or "").strip()
    if not text or text.lower() in ("no errors", "ok"):
        return True, "Hyprland reports no config errors"
    return False, "Hyprland config errors: " + " / ".join(text.splitlines()[:5])


def check_process(vm, c, out):
    name = c["name_of_process"]
    ok = wait_for(lambda: vm.session(f"pgrep -x {shlex.quote(name)}").returncode == 0,
                  c.get("timeout", 20))
    return (True, f"{name} is running") if ok else (False, f"{name} is not running")


def check_command(vm, c, out):
    p = vm.session(c["run"], timeout=c.get("timeout", 120))
    tail = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-3:]
    return p.returncode == 0, f"exit {p.returncode}" + (": " + " / ".join(tail) if tail else "")


def check_workspace_click(vm, c, out):
    """Click along the bar like a person would; a workspace button must switch workspace."""
    ns = c.get("namespace", "waybar")
    layer = wait_for(lambda: find_layer(vm, ns), c.get("timeout", 30))
    if not layer:
        return False, f"no '{ns}' bar on screen to click"
    mons = hyprjson(vm, "monitors") or []
    if not mons:
        return False, "Hyprland reports no monitor"
    width, height = mons[0]["width"], mons[0]["height"]

    def active():
        ws = hyprjson(vm, "activeworkspace") or {}
        return ws.get("id")

    start = active()
    # by default sweep the middle row of the bar's surface; a bar whose surface is
    # larger than what it draws can say where its buttons are with y / x_from / x_to
    y = c.get("y", layer["y"] + layer["h"] // 2)
    step = c.get("step", 14)
    x_from = c.get("x_from", layer["x"] + 4)
    x_to = c.get("x_to", layer["x"] + layer["w"] - 4)
    time.sleep(c.get("settle", 3))          # let the bar finish drawing its buttons
    for x in range(x_from, x_to, step):
        vm.qmp.click(x, y, width, height)
        time.sleep(0.25)
        now = active()
        if now is not None and now != start:
            vm.qmp.screenshot(out / "after-workspace-click.png")
            return True, f"clicking the bar at x={x} switched workspace {start} -> {now}"
    vm.qmp.screenshot(out / "after-workspace-click.png")
    return False, (f"clicked every {step}px across the '{ns}' bar (x {x_from}-{x_to}, y {y}) and "
                   f"the workspace never changed from {start}")


CHECKS = {
    "layer": check_layer,
    "no-config-errors": check_config_errors,
    "process": check_process,
    "command": check_command,
    "workspace-click": check_workspace_click,
}


# ── the run ─────────────────────────────────────────────────────────────────
def run(args):
    cfg_path = Path(args.config).resolve()
    cfg = tomllib.loads(cfg_path.read_text())
    date = args.date or cfg.get("snapshot", {}).get("date", "")
    packages = BASE_PACKAGES + cfg.get("packages", {}).get("install", ["hyprland"])
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work = out / "vm"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()

    for c in cfg.get("check", []):
        if c.get("type") not in CHECKS:
            die(f"unknown check type {c.get('type')!r}; known: {', '.join(CHECKS)}")

    vm = VM(work)
    results, versions, status, skipped = [], {}, "error", []
    try:
        vm.start(cfg.get("vm", {}).get("memory", 4096), cfg.get("vm", {}).get("cpus", 2), date)

        log("installing packages " + (f"as of {date}" if date else "(latest)"))
        vm.sh(f"DATE={shlex.quote(date)}\nPACKAGES={shlex.quote(' '.join(packages))}\n" + PROVISION,
              stream=True)
        names = " ".join(shlex.quote(p) for p in packages)
        for line in vm.sh(f"pacman -Q {names} 2>/dev/null || true").stdout.splitlines():
            name, _, ver = line.partition(" ")
            versions[name] = ver

        optional = cfg.get("packages", {}).get("optional", [])
        if optional:
            names = " ".join(shlex.quote(p) for p in optional)
            p = vm.sh(f"for p in {names}; do pacman -Si \"$p\" >/dev/null 2>&1 && echo \"$p\"; done")
            have = p.stdout.split()
            skipped = [p for p in optional if p not in have]
            if skipped:
                log("optional packages not in the Arch repos, skipped: " + " ".join(skipped))
            if have:
                vm.sh("sudo pacman -S --noconfirm --needed " + " ".join(shlex.quote(p) for p in have),
                      stream=True)

        conf_dir = cfg.get("config", {}).get("dir")
        if conf_dir:
            vm.push((cfg_path.parent / conf_dir).resolve(), f"/home/{USER}/.config")

        setup = cfg.get("setup", {}).get("script")
        if setup:
            log(f"running the setup script {setup}")
            vm.sh((cfg_path.parent / setup).read_text(), stream=True)

        log("starting the desktop session")
        # the program the login runs; a config that expects a session manager names it here
        command = cfg.get("session", {}).get("command", "/usr/bin/Hyprland")
        vm.sh(f"SESSION_COMMAND={shlex.quote(command)}\n" + START_SESSION)
        up = wait_for(lambda: hyprjson(vm, "monitors"), 90, every=2)
        if not up:
            results.append({"name": "Hyprland starts and has a monitor", "ok": False,
                            "detail": "hyprctl never answered; see session.log"})
        else:
            m = up[0]
            results.append({"name": "Hyprland starts and has a monitor", "ok": True,
                            "detail": f"{m.get('name')} {m.get('width')}x{m.get('height')}"})
            time.sleep(cfg.get("session", {}).get("settle", 5))
            for c in cfg.get("check", []):
                name = c.get("name", c["type"])
                log(f"check: {name}")
                try:
                    ok, detail = CHECKS[c["type"]](vm, c, out)
                except Exception as e:                      # a broken check is a failed check
                    ok, detail = False, f"check crashed: {e}"
                results.append({"name": name, "ok": ok, "detail": detail})
            try:
                vm.qmp.screenshot(out / "screenshot.png")
            except Exception as e:
                log(f"screenshot failed: {e}")
        (out / "session.log").write_text(
            vm.sh("sudo journalctl -u waycheck-session --no-pager -o cat | tail -400",
                  check=False).stdout or "")
        status = "pass" if all(r["ok"] for r in results) else "fail"
    finally:
        if args.keep:
            log(f"--keep: VM left running, ssh -i {vm.key} -p {vm.port} {USER}@127.0.0.1")
        else:
            vm.stop()
        report(out, cfg_path, date, versions, results, status, skipped)
    return 0 if status == "pass" else 1


def report(out, cfg_path, date, versions, results, status, skipped=()):
    (out / "results.json").write_text(json.dumps(
        {"status": status, "config": str(cfg_path), "snapshot": date or "latest",
         "versions": versions, "skipped_packages": list(skipped), "checks": results}, indent=2) + "\n")
    lines = [f"## waycheck: {status.upper()}", "",
             f"Packages: **{date or 'latest'}**  ",
             "Versions: " + (", ".join(f"`{k} {v}`" for k, v in versions.items()) or "unknown"),
             *(["", "Not in the Arch repos, skipped: " + ", ".join(f"`{p}`" for p in skipped)]
               if skipped else []),
             "", "| | check | what happened |", "|---|---|---|"]
    for r in results:
        detail = r["detail"].replace("|", "\\|")
        lines.append(f"| {'✅' if r['ok'] else '❌'} | {r['name']} | {detail} |")
    text = "\n".join(lines) + "\n"
    (out / "report.md").write_text(text)
    print("\n" + text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(text + "\n")


def main():
    ap = argparse.ArgumentParser(prog="waycheck")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="boot the desktop in a VM and run the checks")
    r.add_argument("config", help="path to waycheck.toml")
    r.add_argument("--out", default="waycheck-out", help="where the report goes")
    r.add_argument("--date", help="use the Arch archive as of YYYY/MM/DD instead of today")
    r.add_argument("--keep", action="store_true", help="leave the VM running afterwards")
    args = ap.parse_args()
    sys.exit(run(args))


if __name__ == "__main__":
    main()
