#!/usr/bin/env python3
"""User-run login only. No device commands. Reviewed helper dependencies are not installed here."""
import argparse
import asyncio
import contextlib
import fcntl
import getpass
import hashlib
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import runpy
import stat
import sys
import tempfile
import time
import types

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'roles/desk_homeassistant/files'))
sys.path.insert(0,str(ROOT/'roles/desk_smart_devices/files'))
from cloud_schedules import MI

EXTRACTOR_SHA='e4eb8220df0f68c945c21cde5dbc5a0a276e7a035857b568d9423788ef192a30'


class LoginFailure(Exception):
    """Only locally selected, non-secret diagnostics may reach the terminal."""


def save(path,provider,session,devices,before):
    """Update just the owned JSON variable, compare before replacement, never print values."""
    path=Path(path)
    if path.is_symlink():raise ValueError('Symlink denied')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX)
        st=os.fstat(fd)
        if st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)!=0o600 or not stat.S_ISREG(st.st_mode):raise ValueError('Private 0600 JSON required')
        if path.read_bytes()!=before:raise ValueError('File changed during login; retry')
        value=json.loads(before);cloud=value.setdefault('vault_desk_smart_devices_cloud',{})
        cloud.setdefault('accounts',{})[provider]=session
        # Relogin removes only this provider's previous device mapping.
        mapping=cloud.setdefault('devices',{})
        for key in list(mapping):
            if mapping[key].get('provider')==provider:del mapping[key]
        mapping.update(devices)
        with tempfile.NamedTemporaryFile(dir=path.parent,prefix='.cloud-login-',delete=False) as out:
            temp=Path(out.name)
            try:
                os.fchmod(out.fileno(),0o600);out.write(json.dumps(value,indent=2).encode()+b'\n');out.flush();os.fsync(out.fileno())
                if path.read_bytes()!=before:raise ValueError('File changed; retry')
                os.replace(temp,path)
                directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
                try:os.fsync(directory)
                finally:os.close(directory)
            finally:temp.unlink(missing_ok=True)
    finally:os.close(fd)


def xiaomi(args):
    source=args.extractor
    if source is None or hashlib.sha256(source.read_bytes()).hexdigest()!=EXTRACTOR_SHA:
        raise ValueError('Provide the reviewed Xiaomi extractor')
    old=sys.argv;sys.argv=[str(source),'--log_level','CRITICAL','--server',args.region]
    try:ns=runpy.run_path(str(source),run_name='smart_cloud_library')
    finally:sys.argv=old
    g=ns['PasswordXiaomiCloudConnector'].login.__globals__
    images=[]
    def image(content,**kwargs):
        fd,path=tempfile.mkstemp(prefix='xiaomi-cloud-login-',suffix='.jpg')
        with os.fdopen(fd,'wb') as out:out.write(content)
        images.append(Path(path))
        print('Open private QR/captcha image:',path,flush=True)
    g['present_image_image']=image
    g['print_if_interactive']=lambda *a,**k:None
    g['input']=lambda *a,**k:getpass.getpass('Xiaomi verification code: ')
    cls=ns['QrCodeXiaomiCloudConnector' if args.auth=='qr' else 'PasswordXiaomiCloudConnector']
    if args.auth=='password':
        g['args'].username=getpass.getpass('Xiaomi account: ')
        g['args'].password=getpass.getpass('Xiaomi password: ')
    connector=cls();request=connector._session.request
    connector._session.request=lambda *a,**k:request(*a,**dict({'timeout':20},**k))
    try:
        if not connector.login():raise ValueError('Xiaomi login/verification incomplete')
        result=dict(region=args.region,user_id=str(connector.userId),ssecurity=connector._ssecurity,
            service_token=connector._serviceToken,
            pass_token=getattr(connector,'_passToken',None) or getattr(connector,'_pass_token',None),
            expires_at=time.time()+86400)
        if not all(result[k] for k in ('user_id','ssecurity','service_token','pass_token')):raise ValueError('Incomplete Xiaomi session')
        return result
    finally:
        if hasattr(g['args'],'password'):g['args'].password=None
        if hasattr(connector,'_password'):connector._password=None
        connector._session.close()
        for image_path in images:image_path.unlink(missing_ok=True)


async def ewelink(args):
    from aiohttp import ClientSession, ClientTimeout
    src=args.sonoff_source
    if src is None:raise ValueError('Provide reviewed SonoffLAN core/ewelink source directory')
    pkg=types.ModuleType('_smart_cloud_ewelink');pkg.__path__=[str(src)];sys.modules[pkg.__name__]=pkg
    def load(name):
        spec=importlib.util.spec_from_file_location(pkg.__name__+'.'+name,src/(name+'.py'))
        mod=importlib.util.module_from_spec(spec);sys.modules[spec.name]=mod;spec.loader.exec_module(mod);return mod
    load('base');mod=load('cloud')
    account=getpass.getpass('eWeLink email/phone: ');password=getpass.getpass('eWeLink password: ')
    try:
        async with ClientSession(timeout=ClientTimeout(total=20),trust_env=False) as http:
            cloud=mod.XRegistryCloud(http)
            try:await cloud.login(account.strip(),password,args.country)
            except mod.AuthError:
                raise LoginFailure('eWeLink rejected login. Check account/country and app verification; no details printed.') from None
            except (asyncio.TimeoutError,OSError):
                raise LoginFailure('eWeLink network/TLS timeout or connection failure; no credential details printed.') from None
            if not cloud.auth.get('rt'):
                raise LoginFailure('eWeLink login succeeded but supplied no refresh token; nothing saved.')
            return dict(region=cloud.region,at=cloud.auth['at'],rt=cloud.auth['rt'],appid=mod.APP[0],expires_at=time.time()+29*86400)
    finally:password=None


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('provider',choices=['xiaomi','ewelink'])
    parser.add_argument('--vars',type=Path,default=ROOT/'secret/smart-devices/vars.yml')
    parser.add_argument('--region',default='cn')
    parser.add_argument('--auth',choices=['qr','password'],default='qr')
    parser.add_argument('--extractor',type=Path)
    parser.add_argument('--sonoff-source',type=Path)
    parser.add_argument('--country',default='+84')
    args=parser.parse_args();os.umask(0o077);logging.disable(logging.CRITICAL)
    if not sys.stdin.isatty():raise ValueError('Run interactively in a terminal; no password echo fallback')
    # Do not authenticate until local persistence is known to be safe.
    st=args.vars.lstat()
    if args.vars.is_symlink() or not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)!=0o600:
        raise ValueError('vars must be current-user owned 0600 JSON')
    before=args.vars.read_bytes();value=json.loads(before)
    inventory=value.get('desk_smart_devices_devices')
    if inventory is None:inventory=json.loads((ROOT/'roles/desk_smart_devices/config.example.json').read_bytes())['devices']
    driver={'xiaomi':'miio','ewelink':'ewelink'}[args.provider]
    devices={}
    for d in inventory:
        if d['driver']!=driver:continue
        item=dict(provider=args.provider,timezone='Asia/Ho_Chi_Minh')
        if driver=='miio':item['did']=str(d['did'])
        elif driver=='ewelink':item['deviceid']=d['deviceid']
        devices[d['id']]=item
    if not devices:raise ValueError('No matching configured devices')
    if args.provider=='xiaomi':
        if args.region not in MI:raise ValueError('Unsupported Xiaomi region')
        session=xiaomi(args)
    else:session=asyncio.run(ewelink(args))
    save(args.vars,args.provider,session,devices,before)
    print('Cloud session saved to private vars; password not saved. No device commands sent.')


if __name__=='__main__':
    try:main()
    except LoginFailure as error:raise SystemExit(str(error))
    except KeyboardInterrupt:raise SystemExit('Login cancelled; no credential details printed')
    except Exception:raise SystemExit('Cloud login failed; details withheld. Check region, dependencies and verification locally.')
