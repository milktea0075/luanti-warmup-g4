"""Optional read-only snapshot of one G4 game and one current backup. No game traffic."""
import hashlib
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import guard
import r6

WORLD_KEY = "world/world.tar.gz"
EXTRA = ("vpc", "elastic_ip", "nacl", "ingress", "guard_mode")
GUEST = ("world_mount", "world_id", "container_image", "monitor_routes")


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def fingerprint(rows):
    # Rule numbers stay in each row. Reordering API arrays is not a change of policy.
    canonical = sorted(json.dumps(row, sort_keys=True, separators=(",", ":")) for row in rows)
    return hashlib.sha256(json.dumps(canonical).encode()).hexdigest()


def network(ec2, c):
    reservations = ec2.describe_instances(InstanceIds=[c["instance"]])["Reservations"]
    if len(reservations) != 1 or reservations[0]["OwnerId"] != c["account"]:
        raise ValueError("Unexpected owner")
    item, = reservations[0]["Instances"]
    if item["InstanceId"] != c["instance"]:
        raise ValueError("Unexpected instance")
    nic, = item["NetworkInterfaces"]
    state = item["State"]["Name"]
    groups = sorted(row["GroupId"] for row in nic["Groups"])
    config = dict(game_instance=item["InstanceId"], network_interface=nic["NetworkInterfaceId"],
                  vpc=item["VpcId"], security_groups=groups)
    cloud = {"ec2": state == "running" if state in
             {"pending", "running", "stopping", "stopped", "shutting-down", "terminated"} else None}
    return config, cloud, nic


def ingress(ec2, c, config):
    if config["security_groups"] != [c["group"]]:
        raise ValueError("Binding changed")
    rules = list(r6.pages(ec2, "describe_security_group_rules", "SecurityGroupRules",
                          Filters=[{"Name": "group-id", "Values": [c["group"]]}]))
    included = [r for r in rules if not r["IsEgress"]]
    sources = []
    effective = []
    for r in included:
        proto = r["IpProtocol"]
        source = (r.get("CidrIpv4") or r.get("CidrIpv6") or r.get("PrefixListId")
                  or r.get("ReferencedGroupInfo", {}).get("GroupId"))
        if not source:
            raise ValueError("Unrecognized source")
        effective.append([proto, r.get("FromPort"), r.get("ToPort"), source])
        if proto == "-1" or (proto in ("udp", "17") and r["FromPort"] <= 30000 <= r["ToPort"]):
            sources.append(source)
    return {"udp30000_sources": sorted(sources), "ingress": fingerprint(effective)}


def address(ec2, nic):
    row, = ec2.describe_addresses(Filters=[
        {"Name": "network-interface-id", "Values": [nic["NetworkInterfaceId"]]}])["Addresses"]
    if row["PublicIp"] != nic["Association"]["PublicIp"]:
        raise ValueError("Address changed")
    return {"elastic_ip": row["PublicIp"]}


def nacl(ec2, nic):
    acl, = ec2.describe_network_acls(Filters=[
        {"Name": "association.subnet-id", "Values": [nic["SubnetId"]]}])["NetworkAcls"]
    if not acl["Entries"]:
        raise ValueError("Missing ACL")
    return {"nacl": acl["NetworkAclId"] + "/" + fingerprint(acl["Entries"])}


def backup(s3, owner):
    obj = s3.head_object(Key=WORLD_KEY, **owner)
    if (obj.get("DeleteMarker") or obj["ContentLength"] <= 0
            or obj.get("VersionId") in ("null", "", None) or obj["LastModified"].tzinfo is None):
        raise ValueError("No usable current version")
    return {"backup_at": obj["LastModified"].isoformat()}


def collect(c, client, session, clock=time.time):
    """Credential/metadata failures remain unknown and cannot mask other signals."""
    config, issues = {}, []
    result = dict(session=session, at=iso(clock()), config=config, unavailable=issues)
    owner = dict(Bucket=c["bucket"], ExpectedBucketOwner=c["account"])

    def capture(name, dest, read):
        try:
            dest.update(read())
        except Exception:
            issues.append(name)

    try:
        ec2 = client("ec2")
        actual, host, nic = network(ec2, c)
        config.update(actual)
        result.update(host)
    except Exception:
        issues.append("host")
    else:
        capture("groups", config, lambda: ingress(ec2, c, config))
        capture("address", config, lambda: address(ec2, nic))
        capture("nacl", config, lambda: nacl(ec2, nic))
    capture("guard", config, lambda: {"guard_mode": guard.read_gate(client("ssm"))["Value"]})
    capture("versioning", config, lambda: {
        "backup_versioning": client("s3").get_bucket_versioning(**owner)["Status"]})
    capture("backup", result, lambda: backup(client("s3"), owner))
    return result


def write_json(dest, data):
    dest = Path(dest)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".new-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)

