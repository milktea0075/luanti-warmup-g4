"""G4 R6 • single-enrolment, read-only Luanti check. No messages or repair APIs."""
import argparse
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta
from receipt_auth import (BadSignature, SetupError, KEY_NAME, create_key, fingerprint,
                          keep_key_out_of, load_key, read_receipt, sign)

ZONE = timezone(timedelta(hours=8))
REGION = "ap-southeast-2"
INTERVAL = 30
STALE = 75
GAP_GRACE = 30
AWS_CLI = None  # absolute path, set by main() before a live probe
def timestamp(t):
    return datetime.fromtimestamp(t, ZONE).isoformat(timespec="seconds")

def enrollment(file):
    data = json.loads(Path(file).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or set(data) != {"account","instance","vpc","eni","group"}:
        raise ValueError("Use exactly the five roster fields")
    if not re.fullmatch(r"[0-9]{8}3895",str(data["account"])) or not isinstance(data["account"],str):
        raise ValueError("Not the registered course account")
    for key,p in (("instance","i"),("vpc","vpc"),("eni","eni"),("group","sg")):
        if not re.fullmatch(p+r"-(?:[0-9a-f]{8}|[0-9a-f]{17})",str(data[key])):
            raise ValueError("Check roster field "+key)
    return data

def approval(file,session,minutes,now):
    """Check the R1 approval record. It is a written record, not proof of identity."""
    try:
        data=json.loads(Path(file).read_text(encoding="utf-8-sig"))
        if set(data)!={"session","approved_by","start","end"}:
            raise ValueError
        start,end=(datetime.fromisoformat(data[k].replace("Z","+00:00")) for k in ("start","end"))
        if start.tzinfo is None or end.tzinfo is None or not data["approved_by"].strip():
            raise ValueError
    except (OSError,ValueError,TypeError,AttributeError):
        raise SetupError("approval.json is missing or invalid") from None
    if data["session"]!=session:
        raise SetupError("approval.json is for another session")
    if not start.timestamp()<=now or now+minutes*60>end.timestamp():
        raise SetupError("The run does not fit inside the approved time window")
    return data

def find_aws(explicit=None,platform=sys.platform,here=None,cwd=None):
    """Use one absolute path, so an aws.exe planted beside the tool is never run."""
    if explicit:
        path=Path(explicit)
        if not path.is_absolute():
            raise SetupError("--aws-cli needs an absolute path")
    elif platform=="win32":
        path=Path(r"C:\Program Files\Amazon\AWSCLIV2\aws.exe")
    else:
        path=Path(shutil.which("aws") or "aws")
    if not path.is_absolute() or not path.is_file():
        raise SetupError("AWS CLI v2 not found. Give its full path with --aws-cli")
    path=path.resolve()
    here=Path(here or Path(__file__).parent).resolve()
    if path.is_relative_to(here) or path.parent==Path(cwd or Path.cwd()).resolve():
        raise SetupError("Refusing an AWS CLI stored in the tool or current folder")
    return str(path)

def read_aws(service,op,*flags):
    if AWS_CLI is None:
        raise FileNotFoundError("AWS CLI path not set")
    args=[AWS_CLI,service,op,*flags,"--region",REGION,"--output","json",
          "--no-cli-pager","--no-cli-auto-prompt","--cli-connect-timeout","2","--cli-read-timeout","3"]
    run=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        timeout=7,check=True,env={**os.environ,"AWS_MAX_ATTEMPTS":"1","AWS_IGNORE_CONFIGURED_ENDPOINT_URLS":"true"})
    return json.loads(run.stdout)

def resolve(site,read):
    if read("sts","get-caller-identity").get("Account")!=site["account"]:
        return None,"account_unknown"
    rr=read("ec2","describe-instances","--instance-ids",site["instance"])["Reservations"]
    if len(rr)!=1 or rr[0].get("OwnerId")!=site["account"] or len(rr[0]["Instances"])!=1:
        return None,"identity_unknown"
    it=rr[0]["Instances"][0]
    if it.get("InstanceId")!=site["instance"] or it.get("VpcId")!=site["vpc"]:
        return None,"identity_unknown"
    if it.get("State",{}).get("Name")!="running":
        return None,"host_not_running"
    ip=it.get("PublicIpAddress","")
    try:
        addr=ipaddress.IPv4Address(ip)
    except ValueError:
        return None,"address_unknown"
    if not addr.is_global or addr.is_multicast or addr.is_reserved:
        return None,"address_unknown"
    for n in it.get("NetworkInterfaces",[]):
        if (n.get("NetworkInterfaceId")==site["eni"] and n.get("Association",{}).get("PublicIp")==ip
            and any(g.get("GroupId")==site["group"] for g in n.get("Groups",[]))):
            return str(addr),"ok"
    return None,"binding_unknown"

def check_game(ip):
    # Same non-login handshake as the course R6 monitor. One bound endpoint.
    magic=bytes.fromhex("4f457403")
    deadline=time.monotonic()+3
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.connect((ip,30000))
        sock.send(magic+bytes.fromhex("00000001"))
        for _ in range(6):
            remaining=deadline-time.monotonic()
            if remaining<=0:
                return False
            sock.settimeout(remaining)
            try:
                buf=sock.recv(128)
            except socket.timeout:
                return False
            if (len(buf)==14 and buf[:8]==magic+bytes.fromhex("00010003")
                 and buf[10:12]==bytes.fromhex("0001") and int.from_bytes(buf[12:14],"big")>1):
                try:
                    sock.send(magic+buf[12:14]+bytes.fromhex("000003"))
                except OSError:
                    pass
                return True
        return False

def observe(site,allowed,read=read_aws,game=check_game):
    try:
        ip,why=resolve(site,read)
    except (OSError,KeyError,ValueError,TypeError,AttributeError,subprocess.SubprocessError):
        return "unknown","aws_read_failed"
    if not ip:
        return "unknown",why
    if not allowed():
        return "unknown","window_closed"
    try:
        return ("up","handshake") if game(ip) else ("down","no_valid_reply")
    except OSError:
        return "unknown","local_or_network_error"

class Streak:
    def __init__(self):
        self.prev=None
        self.last=None
        self.n=0
        self.pending=False
    def change(self,t,s):
        if s not in ("up","down","unknown"):
            raise ValueError("state")
        if self.prev is not None and t-self.prev<25:
            return None
        gap=self.prev is not None and t-self.prev>45
        self.n=(self.n+1 if not gap and s==self.last else 1)
        self.prev,self.last=t,s
        if gap or s=="unknown" or (s=="down" and self.n>=2):
            self.pending=True
        if gap:
            return "P2","sample_gap"
        if s=="unknown":
            return "P2","verify_monitor_or_host"
        if s=="down":
            return ("P2","independent_check") if self.n>=2 or self.pending else ("P3","repeat_check")
        if self.pending and self.n<2:
            return "P2","recheck_pending"
        if self.pending:
            self.pending=False
            return "INFO","reachable_only"
        return "INFO","sample_only"

def record(path, fields):
    if path.exists():
        raise FileExistsError("Use a new session")
    partial=path.with_suffix(".tmp")
    with partial.open("x",encoding="utf8") as f:
        json.dump(fields,f,ensure_ascii=False,sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    partial.rename(path)

def announce(r):
    line=f"{r['time']} | {r['level']} | {r['state']} | {r['reason']} | {r['advice']}"
    print(line,flush=True)
    if r["level"]=="P2" and sys.stdout.isatty():
        try:
            if sys.platform=="win32":
                import winsound
                winsound.MessageBeep()
            else:
                print("\a",end="",flush=True)
        except Exception:
            pass

def sample(folder,mode,machine,start,at,state,reason,seq,key=None):
    if mode=="live" and key is None:
        raise SetupError("Live receipts must be signed")
    decision=machine.change(start,state)
    if decision is None:
        return
    r=dict(session=folder.name,mode=mode,seq=seq,started=start,at=at,time=timestamp(at),
        state=state,reason=reason,streak=machine.n,level=decision[0],advice=decision[1])
    record(folder/f"{seq:04}.json",sign(key,r) if key else r)
    announce(r)
    return r

def demo(folder):
    machine=Streak()
    t=int(time.time())-270
    for i,state in enumerate(("up","down","down","unknown","up","up","up"),1):
        start=t+(i-1)*30+(60 if i==7 else 0)
        sample(folder,"demo",machine,start,start+1,state,"simulation",i)

def monitor(folder,site,minutes,wall=time.time,timer=time.monotonic,sleep=time.sleep,observer=observe,key=None):
    m=Streak()
    start=timer()
    stop_at=wall()+minutes*60
    end=start+minutes*60
    due=start
    seq=0
    while timer()<end and wall()<stop_at:
        if due>=end:
            break
        sleep(max(0,due-timer()))
        now=timer()
        if now>=end or wall()>=stop_at:
            break
        if now-due>5: # late wakeup, never catch up with bursts
            due+=INTERVAL*(1+math.floor((now-due)/INTERVAL))
            continue
        t=wall()
        s,reason=observer(site,lambda: timer()+3<end and wall()+3<stop_at)
        if sample(folder,"live",m,t,wall(),s,reason,seq+1,key):
            seq+=1
        due+=INTERVAL

def latest(folder,key):
    rows=sorted(folder.glob("[0-9][0-9][0-9][0-9].json"))
    if not rows:
        return None
    f=rows[-1]
    r=read_receipt(f,key)
    if (r.get("session")!=folder.name or r.get("mode")!="live" or r.get("seq")!=int(f.stem)
        or r.get("state") not in ("up","down","unknown") or r.get("level") not in ("P2","P3","INFO")):
        raise ValueError("invalid live receipt")
    return r

def watch_state(r,now,begin):
    if r is None:
        return ("P2","heartbeat_missing") if now-begin>=STALE else ("INFO","waiting_first")
    if r["at"]>now+5:
        return "P2","clock_error"
    if now-r["at"]>=STALE:
        return "P2","heartbeat_missing"
    return r["level"],"receipt_"+r["state"]

class Continuity:
    """Notice deleted or missing receipts. Gaps get a short grace for sync order."""
    def __init__(self):
        self.top=0
        self.since=None
    def check(self,folder,r,now):
        seq=r["seq"] if r else 0
        if seq<self.top:
            return "receipt_rollback"
        self.top=seq
        have={int(p.stem) for p in folder.glob("[0-9][0-9][0-9][0-9].json")}
        if all(n in have for n in range(1,seq+1)):
            self.since=None
        elif self.since is None:
            self.since=now
        elif now-self.since>=GAP_GRACE:
            return "sequence_gap"
        return None

def watch(folder,minutes,key):
    order=Continuity()
    begin=time.time()
    end=time.monotonic()+60*minutes
    prev=None
    while time.monotonic()<end:
        now=time.time()
        try:
            r=latest(folder,key)
            lev,reason=watch_state(r,now,begin)
            problem=order.check(folder,r,now)
            if problem and lev!="P2":
                lev,reason="P2",problem
        except BadSignature:
            lev,reason="P2","bad_signature"
        except Exception: # any bad file must raise an alert, never stop the watcher
            lev,reason="P2","unreadable_or_wrong_mode"
        if prev!=(lev,reason) or lev=="P2" and now-last>=60:
            announce(dict(time=timestamp(now),level=lev,state="watch",reason=reason,advice="contact_R6" if lev=="P2" else "observe_only"))
            last=now
        prev=lev,reason
        time.sleep(max(0,min(5,end-time.monotonic())))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=["demo","keygen","probe","watch"],nargs="?",default="demo")
    p.add_argument("--session",default=None)
    p.add_argument("--root",type=Path,default=Path("receipts"))
    p.add_argument("--minutes",type=int,default=10)
    p.add_argument("--approved",action="store_true")
    p.add_argument("--aws-cli",default=None,help="absolute path of the AWS CLI v2 program")
    a=p.parse_args()
    here=Path(__file__).resolve().parent
    if a.mode=="keygen":
        print("receipt.key created. Fingerprint "+fingerprint(create_key(here/KEY_NAME))+". Do not sync, post or commit the file.")
        return
    if not 1<=a.minutes<=240:
        p.error("1..240 minutes")
    sid=a.session or ("demo_"+str(time.time_ns()) if a.mode=="demo" else "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,47}",sid):
        p.error("Use --session with a unique 3..48 character code")
    folder=a.root/sid
    if a.mode=="probe" and not a.approved:
        p.error("Explicit --approved is required for a live drill")
    if a.mode in ("watch","probe"):
        keep_key_out_of(here/KEY_NAME,a.root)
        key=load_key(here/KEY_NAME)
        print("Key fingerprint "+fingerprint(key),flush=True)
    if a.mode=="watch":
        return watch(folder,a.minutes,key)
    if a.mode=="probe":
        approval(here/"approval.json",sid,a.minutes,time.time())
        site=enrollment(here/"roster.json")
        global AWS_CLI
        AWS_CLI=find_aws(a.aws_cli)
    folder.mkdir(exist_ok=False,parents=True)
    if a.mode=="demo":
        return demo(folder)
    return monitor(folder,site,a.minutes,key=key)
if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped.")
    except SetupError as e:
        sys.exit("P2: "+str(e)+". Nothing was started.")
    except (OSError,ValueError,TypeError):
        sys.exit("P2: check enrollment, clock, storage, and unique session. No automatic restart.")
