"""Offline drift comparison, receipt validation and evidence checks. No AWS APIs."""
import argparse, json, os, sys, hashlib, hmac, re
from pathlib import Path
from datetime import datetime, timezone
from receipt_auth import KEY_NAME, SetupError, load_key, read_receipt

FIELDS=("game_instance","network_interface","security_groups","udp30000_sources","world_mount","world_id","container_image","backup_versioning","monitor_routes")
ARRAYS={"security_groups","udp30000_sources","monitor_routes"}

def drift(baseline,actual):
    if not isinstance(baseline,dict) or not isinstance(actual,dict):
        raise ValueError("Invalid snapshot")
    missing,changed=[],[]
    for name in FIELDS:
        a,b=baseline.get(name),actual.get(name)
        def valid(v):
            if name in ARRAYS:
                return isinstance(v,list) and all(isinstance(x,str) and x.strip() for x in v)
            return isinstance(v,str) and bool(v.strip())
        if not valid(a) or not valid(b) or (name in ARRAYS and not a):
            missing.append(name)
        elif (sorted(a)!=sorted(b) if name in ARRAYS else a!=b):
            changed.append(name)
    return {"status":"REVIEW" if missing or changed else "MATCH_SCOPE_ONLY",
            "changed":changed,"unknown":missing,"scope":len(FIELDS)}

def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))

def digest(file):
    h=hashlib.sha256()
    with file.open("rb") as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b""):
            h.update(chunk)
    return h.hexdigest()

MOUNT_POINT=0xA0000003 # Windows junction. Path.is_junction only exists from Python 3.12

def is_link(path):
    return path.is_symlink() or getattr(os.lstat(path),"st_reparse_tag",0)==MOUNT_POINT

def inventory(folder):
    root=Path(folder)
    if not root.is_dir() or is_link(root):
        raise ValueError("Expected an independent evidence directory")
    files={}
    def walk(p):
        for f in sorted(p.iterdir()):
            if is_link(f):
                raise ValueError("No links in evidence folder")
            if f.is_dir():
                walk(f)
            elif f.is_file():
                before=f.stat()
                hv=digest(f)
                after=f.stat()
                if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
                    raise ValueError("Evidence changed during hashing")
                files[f.relative_to(root).as_posix()]=hv
            else:
                raise ValueError("Unexpected file type")
    walk(root)
    return files

def seal(folder,manifest):
    path=Path(manifest)
    if path.resolve().is_relative_to(Path(folder).resolve()):
        raise ValueError("Keep manifest outside the evidence tree")
    files=inventory(folder)
    if not files:
        raise ValueError("Empty evidence")
    with path.open('x',encoding="utf8") as out:
        json.dump(dict(schema="R6-evidence-v1",utc=datetime.now(timezone.utc).isoformat(),sha256=files),out,indent=2,ensure_ascii=False)
    return {"status":"MANIFEST_CREATED","files":len(files),"manifest_sha256":digest(path)}

def verify(folder,manifest,expected):
    """expected is the manifest_sha256 that R1 stored separately when sealing."""
    if not isinstance(expected,str) or not re.fullmatch("[0-9a-fA-F]{64}",expected):
        raise ValueError("Expected value must be 64 hex characters")
    raw=Path(manifest).read_bytes() # hash and parse the same bytes
    actual=hashlib.sha256(raw).hexdigest()
    if not hmac.compare_digest(actual,expected.lower()):
        return dict(status="REVIEW",reason="manifest_does_not_match_R1_value",manifest_sha256=actual)
    original=json.loads(raw.decode("utf-8-sig"))
    if original.get("schema")!="R6-evidence-v1" or not isinstance(original.get("sha256"),dict) or not original["sha256"]:
        raise ValueError("Invalid manifest")
    before=original["sha256"]
    after=inventory(folder)
    wrong=sorted(k for k in before.keys() & after.keys() if before[k]!=after[k])
    return dict(status="MATCH_MANIFEST_ONLY" if after==before else "REVIEW",
        changed=wrong,missing=sorted(before.keys()-after.keys()),added=sorted(after.keys()-before.keys()),manifest_sha256=actual)

def moment(text):
    d=datetime.fromisoformat(text.replace("Z","+00:00"))
    if d.tzinfo is None:
        raise ValueError("Supply an explicit timezone")
    return d.timestamp()

def recovery(folder,after,asof,key):
    """Require fresh consecutive samples after last material change; do not accept a live demo mix."""
    folder=Path(folder)
    if not folder.is_dir() or asof<=after:
        raise ValueError("Check session directory and time range")
    pairs,later,everything,previous=[],[],[],None
    for p in sorted(folder.glob("*.json")):
        if not re.fullmatch("[0-9]{4}",p.stem):
            raise ValueError("Only numbered probe receipts")
        r=read_receipt(p,key)
        if (r.get("session")!=folder.name or r.get("mode")!="live" or r.get("seq")!=int(p.stem)
                or r.get("state") not in ("up","down","unknown")):
            raise ValueError("Wrong session, state, sequence or simulated receipt")
        start,end=r["started"],r["at"]
        if start>end:
            raise ValueError("Invalid timestamp")
        if previous and start<previous["at"]:
            raise ValueError("Unordered or overlapping checks")
        previous=r
        everything.append(r)
        if end>asof:
            later.append(r)
            continue
        if start>after:
            pairs.append(r)
    streak=[]
    for r in pairs:
        if r["state"]!="up" or r.get("reason")!="handshake" or r["at"]-r["started"]>25:
            streak=[]
            continue
        if streak and (r["seq"]!=streak[-1]["seq"]+1 or not 25<=r["started"]-streak[-1]["started"]<=45):
            streak=[]
        streak.append(r)
    fresh=bool(streak) and 0<=asof-streak[-1]["at"]<75
    first_ok=len(streak)>=2 and fresh
    observed=streak[-1]["at"]-streak[1]["at"] if first_ok else 0
    status=("OBSERVED_60S_ONLY" if observed>=60 else "TWO_FRESH_ONLY") if first_ok else "REVIEW"
    failed_later=[r["seq"] for r in later if r["state"]!="up"]
    seen={r["seq"] for r in everything}
    missing=[n for n in range(1,max(seen,default=0)+1) if n not in seen] # the probe never skips a number
    if failed_later or missing:
        status="REVIEW"
    return dict(status=status,consecutive_up=len(streak),fresh=fresh,seconds_observed_after_second=round(observed,2),
        eligible_sample_ids=[x["seq"] for x in streak] if fresh else [],
        ignored_after_asof=len(later),failed_after_asof=failed_later,missing_ids=missing,latest_state=previous["state"] if previous else None,
        player_world_and_incident="MANUAL_REVIEW_REQUIRED")

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="mode",required=True)
    for op in ("drift","seal","verify","recovery"):
        cmd=sub.add_parser(op)
        cmd.add_argument("folder" if op!="drift" else "baseline")
        if op=="verify":
            cmd.add_argument("--expect-sha256",required=True,help="manifest_sha256 kept separately by R1")
        if op=="recovery":
            cmd.add_argument("--key",default=str(Path(__file__).resolve().with_name(KEY_NAME)))
            cmd.add_argument("--after",required=True,help="last service change, ISO 8601 with zone")
            cmd.add_argument("--asof",required=True,help="review time, ISO 8601 with zone")
        else:
            cmd.add_argument("manifest" if op!="drift" else "actual")
    a=parser.parse_args()
    if a.mode=="drift":
        result=drift(read(a.baseline),read(a.actual))
    elif a.mode=="recovery":
        result=recovery(a.folder,moment(a.after),moment(a.asof),load_key(a.key))
    else:
        result=seal(a.folder,a.manifest) if a.mode=="seal" else verify(a.folder,a.manifest,a.expect_sha256)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if result["status"] in ("REVIEW","TWO_FRESH_ONLY"):
        return 1
    return 0
if __name__=="__main__":
    try:
        sys.exit(main())
    except SetupError as e:
        print("REVIEW: "+str(e)+". No clearance granted.",file=sys.stderr)
        sys.exit(2)
    except (RecursionError,ValueError,TypeError,KeyError,AttributeError,OSError,OverflowError) as e:
        print("REVIEW: input or file error ("+type(e).__name__+"). No clearance granted.",file=sys.stderr)
        sys.exit(2)
