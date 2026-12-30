"""Extract only inert game data into a NEW private directory and validate it."""
import argparse
import hashlib
import json
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path

DATABASES = {"map": "blocks", "auth": "auth", "players": "player", "mod_storage": "entries"}
FILES = {f"{n}.sqlite" for n in DATABASES} | {
    "world.mt", "map_meta.txt", "env_meta.txt", "beds_spawns", "force_loaded.txt", "ipban.txt"
}


def require(value, msg):
    if not value:
        raise ValueError(msg)


def check(world):
    settings = dict(line.split(" = ", 1) for line in (world / "world.mt").read_text().splitlines()
                    if " = " in line)
    require(settings.get("gameid") == "minetest", "wrong game")
    for name in ("backend", "mod_storage_backend", "auth_backend", "player_backend"):
        require(settings.get(name) == "sqlite3", "unsupported backend")
    counts = {}
    for name, table in DATABASES.items():
        path = (world / (name + ".sqlite")).resolve(strict=True)
        require(path.parent == world.resolve(), "unexpected database path")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "bad database")
            counts[name] = db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
    require(counts["map"] > 0, "empty map")
    return counts


def restore(archive, dest, digest):
    require(0 < archive.stat().st_size <= 64 * 1024**2, "archive size")
    require(hashlib.sha256(archive.read_bytes()).hexdigest() == digest, "digest mismatch")
    dest.mkdir(mode=0o700, exist_ok=False)
    total = 0
    with tarfile.open(archive, "r|gz") as tar:
        for index, entry in enumerate(tar):
            total += entry.size
            require(index < 64 and 0 <= entry.size <= 128 * 1024**2 and total <= 256 * 1024**2,
                    "extraction limit")
            if entry.isdir() and entry.name in ("world", "config"):
                continue
            require(entry.isfile() and not entry.issparse(), "refuse link or special file")
            if entry.name in ("config/minetest.conf", "config/minetest.conf.bak"):
                continue
            name = entry.name.removeprefix("world/")
            require(name in FILES and entry.name == "world/" + name, "unexpected path or sidecar")
            with (dest / name).open("xb") as out, tar.extractfile(entry) as src:
                while data := src.read(1024 * 1024):
                    out.write(data)
    require((dest / "map_meta.txt").stat().st_size > 0, "missing world metadata")
    return check(dest)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("destination", type=Path)
    p.add_argument("--archive", type=Path)
    p.add_argument("--sha256")
    args = p.parse_args()
    if bool(args.archive) != bool(args.sha256):
        p.error("provide both archive and sha256, or neither for a recheck")
    result = restore(args.archive, args.destination, args.sha256) if args.archive else check(args.destination)
    print(json.dumps(result, sort_keys=True))
