"""Smart devices-owned block only; patterned on camera/HA install_nats.py.

Base roles/nats rerenders overwrite this block, as for camera/HA. Reapply this
installer after a base rollout. Never restore a whole stale server config.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

BEGIN = '    # BEGIN DESK SMART DEVICES USERS\n'
END = '    # END DESK SMART DEVICES USERS\n'
NODES = {'deskb1x','deskb2x','deskb3x'}
PREFIX = 'desk.ha.smart_devices'


def candidate(old, users=None):
    if old.count(BEGIN) != old.count(END) or old.count(BEGIN) > 1:
        raise ValueError('Invalid owned ACL block')
    if BEGIN in old and old.index(BEGIN) > old.index(END):
        raise ValueError('Reversed owned ACL markers')
    text = re.sub(re.escape(BEGIN)+'.*?'+re.escape(END),'',old,flags=re.S)
    marker = '  users: [\n'
    if text.count(marker) != 1:
        raise ValueError('Unexpected NATS layout')
    if users is None:
        return text
    ha={}
    if set(users)=={'workers','ha'}:
        ha,users=users['ha'],users['workers']
        if set(ha)!=NODES:raise ValueError('Three HA power identities required')
    if set(users) != NODES or len({u['user'] for u in users.values()}) != 3:
        raise ValueError('Three distinct smart devices identities required')
    records = []
    for node,user in sorted(users.items()):
        if set(user) != {'user','password'} or not all(isinstance(v,str) and v for v in user.values()):
            raise ValueError('Invalid credentials')
        # Replies target requesting peers; envelope identity/correlation is checked there.
        publish=[PREFIX+'.control.*',PREFIX+'.reply.*.*']
        subscribe=[PREFIX+'.control.'+node,PREFIX+'.reply.'+node+'.*']
        if ha:
            publish += [PREFIX+'.set_reply.*.*']
            publish += [PREFIX+'.set.'+peer for peer in sorted(NODES)]
            publish += [PREFIX+'.set_reply.'+peer+'.aquarium.*' for peer in sorted(NODES)]
            subscribe += [PREFIX+'.set.'+node,PREFIX+'.set_reply.'+node+'.aquarium.*']
        records.append(dict(user,permissions=dict(publish={'allow':publish},subscribe={'allow':subscribe})))
    names=[u['user'] for u in users.values()]
    for node,user in sorted(ha.items()):
        if set(user)!={'user','password'} or not all(isinstance(v,str) and v for v in user.values()):raise ValueError('Invalid HA credentials')
        names.append(user['user'])
        records.append(dict(user,permissions=dict(
            publish={'allow':[PREFIX+'.set.'+n for n in sorted(NODES)]},
            subscribe={'allow':[PREFIX+'.set_reply.'+node+'.*']})))
    if len(set(names))!=len(names):raise ValueError('Duplicate broker identities')
    block = BEGIN+''.join('    '+json.dumps(v)+'\n' for v in records)+END
    return text.replace(marker,marker+block,1)


def replace(path,before,new,run=subprocess.run):
    with tempfile.NamedTemporaryFile('w',dir=path.parent,prefix='.nats-smart devices-',delete=False) as stream:
        temp = Path(stream.name)
        os.chmod(temp,0o600)
        stream.write(new)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        run(['/usr/sbin/nats-server','-t','-c',str(temp)],check=True,capture_output=True,timeout=5)
        if path.read_text() != before:
            raise ValueError('Concurrent NATS config change')
        st = path.stat()
        os.chown(temp,st.st_uid,st.st_gid)
        os.chmod(temp,st.st_mode & 0o777)
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def apply(path,users,run=subprocess.run):
    old = path.read_text()
    new = candidate(old,users)
    if new == old:
        return False
    replace(path,old,new,run)
    reload = ['systemctl','kill','--kill-who=main','--signal=HUP','nats-server']
    try:
        run(reload,check=True,capture_output=True,timeout=5)
    except Exception:
        # Re-read current file, remove ONLY our block; preserve all other users/routes.
        current = path.read_text()
        replace(path,current,candidate(current),run)
        run(reload,check=True,capture_output=True,timeout=5)
        raise RuntimeError('Smart devices reload failed; owned ACL block removed')
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--remove',action='store_true')
    args = parser.parse_args()
    with open('/run/lock/desk-smart-devices-nats.lock','w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        users = None if args.remove else json.loads(Path('/etc/desk-smart-devices/nats-users.json').read_bytes())
        print('changed' if apply(Path('/etc/nats-server.conf'),users) else 'unchanged')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Smart devices ACL update failed; credentials withheld; inspect config/service privately')
