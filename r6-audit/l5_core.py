"""Use R1's verified Level 5 code without copying a second implementation into git."""
import hashlib
import importlib
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "security-fix"
LOCAL = HERE / ".private" / "security-fix"
# R1 aaad4b8, identical Python sources on main 625e17f. Normalize Git CRLF checkouts.
PIN = {
    "proof.py": "0042d509f1f5cf78ae802f838033f6704d54eb9972b8c81cf465d1c18df755c2",
    "receipt_auth.py": "3e512c07678bb16c109d12e79ab7b5c8a15b8b57590a9b01b5bf440f82a1a77e",
    "r6_l5.py": "f02cc98bcec1c94bd4bb856e941695637798b9bc5ee12299ea7f737c7a4b6eb4",
}


def checked(name, data):
    data = data.replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != PIN[name]:
        raise ValueError("R1 core version mismatch. Review the pinned release first.")
    return data


def install(archive, target=LOCAL):
    """For the pre-merge PR ZIP. Only allow the three expected files, never extractall."""
    files = {}
    with zipfile.ZipFile(archive) as source:
        for name in PIN:
            matches = [p for p in source.infolist()
                       if p.filename.split("/")[-2:] == ["security-fix", name]]
            if len(matches) != 1 or matches[0].file_size > 64000:
                raise ValueError("Expected one security-fix folder from R1")
            files[name] = checked(name, source.read(matches[0]))
    target.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        (target / name).write_bytes(data)


def load():
    root = SHARED if SHARED.exists() else LOCAL
    if not root.is_dir():
        raise FileNotFoundError("Use python l5_core.py <R1 ZIP> or check out the merged tree.")
    for name in PIN:
        checked(name, (root / name).read_bytes())
    sys.path.insert(0, str(root))
    try:
        modules = []
        for name in ("receipt_auth", "r6_l5", "proof"):
            mod = importlib.import_module(name)
            if Path(mod.__file__).resolve() != (root / (name + ".py")).resolve():
                raise ValueError("Unexpected module location")
            modules.append(mod)
        return tuple(modules)
    finally:
        sys.path.remove(str(root))


if __name__ == "__main__":
    if len(sys.argv) == 2:
        install(sys.argv[1])
    load()
    print("R1 core verified · aaad4b8")

