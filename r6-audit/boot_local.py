"""Run a second copy under Bubblewrap in a disposable Linux worker. No AWS access needed."""
import argparse
import hashlib
import json
import os
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from restore_check import check, require, restore


def handshake(port):
    magic = bytes.fromhex("4f457403")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.connect(("127.0.0.1", port))
        sock.send(magic + bytes.fromhex("00000001"))
        for _ in range(6):
            b = sock.recv(128)
            if (len(b) == 14 and b[:8] == magic + bytes.fromhex("00010003")
                    and b[10:12] == bytes.fromhex("0001") and int.from_bytes(b[12:14], "big") > 1):
                sock.send(magic + b[12:14] + bytes.fromhex("000003"))
                return
    raise RuntimeError("protocol check failed")


def binding(port):
    found = []
    for table in ("udp", "udp6"):
        path = Path("/proc/net") / table
        if path.exists():
            for line in path.read_text().splitlines()[1:]:
                ip, p = line.split()[1].split(":")
                if int(p, 16) == port:
                    found.append(ip)
    return found


def stop_game(group):
    """Only signal the Luanti process spawned in our dedicated process group."""
    for path in Path("/proc").glob("[0-9]*"):
        try:
            pid = int(path.name)
            if os.getpgid(pid) == group and (path / "comm").read_text().strip() == "luantiserver":
                os.kill(pid, signal.SIGINT)
                return
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue


def boot(archive, digest, root, game):
    start = time.monotonic()
    require((root / "usr/local/bin/luantiserver").is_file(), "missing Luanti")
    require((game / "game.conf").is_file(), "missing game")
    with tempfile.TemporaryDirectory() as d:
        temp = Path(d)
        home = temp / "home"
        home.mkdir()
        world = home / "world"
        before = restore(archive, world, digest)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        require(not binding(port), "port already in use")
        conf = temp / "safe.conf"
        conf.write_text("bind_address = 127.0.0.1\nenable_ipv6 = false\nserver_announce = false\n"
                        "enable_mod_security = true\nmax_users = 1\n" + f"port = {port}\n")
        cmd = ["bwrap", "--ro-bind", str(root), "/", "--proc", "/proc", "--dev", "/dev",
               "--tmpfs", "/tmp", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
               "--clearenv", "--setenv", "HOME", "/var/lib/minetest", "--cap-drop", "ALL",
               "--die-with-parent", "--bind", str(home), "/var/lib/minetest",
               "--ro-bind", str(game), "/usr/local/share/luanti/games/minetest_game",
               "--ro-bind", str(conf), "/etc/minetest/minetest.conf", "--chdir", "/var/lib/minetest",
               "/usr/local/bin/luantiserver", "--config", "/etc/minetest/minetest.conf",
               "--world", "/var/lib/minetest/world", "--gameid", "minetest", "--logfile", ""]
        with tempfile.TemporaryFile() as log:
            proc = subprocess.Popen(cmd, stdout=log, stderr=log, start_new_session=True)
            times = []
            try:
                for _ in range(150):
                    if proc.poll() is not None:
                        log.seek(0)
                        errors = [l[:180] for l in log.read().decode(errors="replace").splitlines()
                                  if "ERROR" in l or "bwrap:" in l]
                        raise RuntimeError("game startup failed " + str(errors[:3]))
                    if binding(port):
                        break
                    time.sleep(.2)
                for n in range(2):
                    if n:
                        time.sleep(30)
                    require(proc.poll() is None and binding(port) == ["0100007F"], "not loopback only")
                    handshake(port)
                    times.append(round(time.monotonic()-start, 3))
            finally:
                if proc.poll() is None:
                    stop_game(proc.pid)
                    try:
                        proc.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
            require(proc.returncode == 0 and not binding(port), f"shutdown failed {proc.returncode}")
        after = check(world)
        require(before == after, "review database counts")
        require(hashlib.sha256(archive.read_bytes()).hexdigest() == digest, "original changed")
        return {"handshake_seconds":times,"database_counts":before,"clean_shutdown":True,
                "post_check":True,"duration":round(time.monotonic()-start,3)}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("archive", "root", "game"):
        p.add_argument(arg, type=Path)
    p.add_argument("--sha256", required=True)
    args = p.parse_args()
    print(json.dumps(boot(args.archive, args.sha256, args.root.resolve(), args.game.resolve())))
