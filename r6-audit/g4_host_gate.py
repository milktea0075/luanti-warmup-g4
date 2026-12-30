#!/usr/bin/python3
"""G4 host integration. No boto3, no IAM writes, no changes to the running game."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REGION = 'ap-southeast-2'
TABLE = 'luanti-g4-world-maintenance'
KEY = 'G4-world'
ROOT = Path('/etc/systemd/system')
BASE = Path('/opt/g4-maintenance-v1')
PROGRAM = BASE / 'g4_host_gate.py'
DROP = '75-g4-maintenance.conf'
GUARD = 'g4guard.service'
BACKUP = 'luanti-backup.service'
TNT = ('luanti-tnt-guard.service', 'tnt-guard.service')
ENV = dict(PATH='/usr/local/bin:/usr/bin:/bin', HOME='/nonexistent', AWS_PAGER='',
           AWS_CONFIG_FILE='/dev/null', AWS_SHARED_CREDENTIALS_FILE='/dev/null',
           AWS_MAX_ATTEMPTS='2', AWS_EC2_METADATA_V1_DISABLED='true',
           AWS_METADATA_SERVICE_TIMEOUT='2', LC_ALL='C')


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def command(args, timeout=20):
    return subprocess.run(args, env=ENV, check=True, timeout=timeout, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


def aws(*args):
    cli = next((x for x in ('/usr/local/bin/aws', '/usr/bin/aws') if Path(x).is_file()), None)
    require(cli is not None, 'AWS CLI missing')
    raw = command([cli, '--region', REGION, '--output', 'json', '--cli-connect-timeout',
                   '2', '--cli-read-timeout', '3', *args])
    data = json.loads(raw)
    require(isinstance(data, dict), 'invalid AWS response')
    return data


def stage():
    result = aws('dynamodb', 'get-item', '--table-name', TABLE,
                 '--key', json.dumps({'Resource': {'S': KEY}}), '--consistent-read',
                 '--projection-expression', '#r,#s',
                 '--expression-attribute-names', '{"#r":"Resource","#s":"Stage"}',
                 '--return-consumed-capacity', 'TOTAL')
    # ConsumedCapacity distinguishes a successful empty read from empty/malformed output.
    require(result.get('ConsumedCapacity', {}).get('TableName') == TABLE, 'unknown lock read')
    if 'Item' not in result:
        return None
    row = result['Item']
    require(row.get('Resource') == {'S': KEY}, 'wrong lock item')
    value = row['Stage']['S']
    require(isinstance(value, str) and value, 'invalid stage')
    return value


def permits(unit, value):
    require(unit in (GUARD, BACKUP, *TNT), 'unrecognised unit')
    # A SHORT host operation is not a maintenance window for the running R2 guard.
    if unit == GUARD:
        return value in (None, 'SHORT', 'RUNNING_resume', 'RESUMED')
    return value is None


def condition(unit):
    if permits(unit, stage()):
        return 0
    print('G4 maintenance in progress, skipped', unit, file=sys.stderr)
    return 1


def prop(unit, key):
    return command(['/usr/bin/systemctl', 'show', '--value', '-p', key, unit])


def select_units():
    found = [u for u in TNT if prop(u, 'LoadState') == 'loaded']
    require(len(found) == 1, 'identify exactly one TNT service')
    units = [GUARD, BACKUP, found[0]]
    for unit in units:
        require(prop(unit, 'LoadState') == 'loaded' and prop(unit, 'Id') == unit, 'check unit')
        require(prop(unit, 'User') in ('', 'root'), 'review service account')
        require(prop(unit, 'PrivateNetwork') == 'no', 'review network isolation')
        require(not prop(unit, 'RootDirectory'), 'review service root')
        if unit != GUARD:
            timer = unit[:-8] + '.timer'
            require(prop(timer, 'LoadState') == 'loaded' and unit in prop(timer, 'Triggers').split(),
                    'check timer target')
            require(prop(unit, 'Type') == 'oneshot', 'review long-running service')
    return units


def verify_stopped(units):
    for u in units:
        for v in ([u] if u == GUARD else [u[:-8] + '.timer', u]):
            require(prop(v, 'ActiveState') == 'inactive' and prop(v, "Job").strip() in ("", "0", "[not set]"),
                    'automation active or pending: ' + v)


def dropin(unit):
    return ('[Service]\nExecCondition=/usr/bin/python3 -I -B ' + str(PROGRAM) +
            ' condition ' + unit + '\n').encode()


def files(units):
    return {PROGRAM: Path(__file__).resolve().read_bytes(),
            **{ROOT / (u + '.d') / DROP: dropin(u) for u in units}}


def trusted(path):
    meta = path.stat()
    return meta.st_uid == 0 and not meta.st_mode & 0o022


def checked_files(items):
    for path, expected in items.items():
        require(path.resolve() == path and path.is_file() and trusted(path.parent) and
                trusted(path) and path.read_bytes() == expected,
                'missing, changed or unsafe managed file: ' + str(path))


def reload_units():
    command(['/usr/bin/systemctl', 'daemon-reload'], 45)


def verify(units):
    checked_files(files(units))
    for unit in units:
        require(str(PROGRAM) + ' condition ' + unit in prop(unit, 'ExecCondition'),
                'condition not loaded: ' + unit)


def install(units):
    items = files(units)
    if all(p.exists() for p in items):
        verify(units)
        return
    require(not any(p.exists() or p.is_symlink() for p in items), 'partial/old install, stop')
    require(stage() is None, 'lock in use')
    created = []
    try:
        for path, data in items.items():
            require(path.parent.resolve() == path.parent, 'unexpected symlink')
            path.parent.mkdir(mode=0o755, exist_ok=True)
            require(trusted(path.parent), 'unsafe directory')
            with path.open('xb') as f:
                created.append(path)
                f.write(data)
            path.chmod(0o644)
        reload_units()
        verify(units)
        require(stage() is None, 'lock changed during install')
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        reload_units()
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['condition', 'preflight', 'install', 'verify', 'quiescent', 'remove'])
    p.add_argument('unit', nargs='?')
    p.add_argument('--instance')
    args = p.parse_args()
    if args.action == 'condition':
        return condition(args.unit)
    require(os.geteuid() == 0 and not args.unit, 'expected root and --instance')
    require(re.fullmatch('i-[0-9a-f]{17}', args.instance or '') and
            Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip() == args.instance,
            'host ID mismatch')
    who = aws('sts', 'get-caller-identity')
    require(who['Account'].endswith('3895') and who['Arn'] ==
            'arn:aws:sts::' + who['Account'] + ':assumed-role/luanti-ec2-role/' + args.instance,
            'unexpected EC2 identity')
    require(int(command(['/usr/bin/systemctl','--version']).split()[1]) >= 243,'systemd too old')
    units = select_units()
    state = stage()
    print('DynamoDB', 'FREE' if state is None else 'HELD', 'units', ', '.join(units))
    if args.action == 'quiescent':
        verify(units)
        require(state in ('HELD', 'RUNNING_hold', 'READY'), 'maintenance required')
        verify_stopped(units)
        require(stage() == state, 'stage changed')
        print('Host automations inactive. R1 must check the same ticket and R3 pause.')
        return 0
    if args.action == 'remove':
        items = files(units)
        checked_files(items)
        require(state is None, 'maintenance active')
        for path in reversed(list(items)):
            path.unlink()
        reload_units()
        require(all(str(PROGRAM) not in prop(u,'ExecCondition') for u in units), 'verify removal')
    elif args.action == 'install':
        install(units)
    elif args.action == 'verify':
        verify(units)
    print(args.action, 'OK. No service restarted.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        # ExecCondition interprets 1..254 as a skip. Uncertain state must be visible as failure.
        detail = str(exc) if type(exc) is ValueError else type(exc).__name__
        print('G4 lock check failed:', detail, file=sys.stderr)
        sys.exit(255)
