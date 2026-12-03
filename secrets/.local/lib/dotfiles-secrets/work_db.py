"""Private DB metadata/pass references; delivery is deferred and secret values stay in memory."""
import base64
import json
import os
import re
import shlex
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
PUBLIC_ROOT = PACKAGE_ROOT.parent if PACKAGE_ROOT.name == 'secrets' and (PACKAGE_ROOT.parent / 'scripts/bootstrap.sh').is_file() else None
FIELDS = {'transport', 'target', 'host', 'user', 'database', 'port', 'pass_entry'}


def validate_profile(profile):
    if not isinstance(profile, dict) or set(profile) not in (FIELDS, FIELDS | {'pod'}):
        raise ValueError('DB profiles contain metadata and references only')
    if 'pod' in profile:
        pod = profile['pod']
        if not isinstance(pod, dict) or set(pod) != {'namespace', 'pod', 'container'}:
            raise ValueError('Invalid pod metadata')
        for key, value in pod.items():
            pattern = r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?' if key == 'pod' else r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?'
            if not isinstance(value, str) or len(value) > (253 if key == 'pod' else 63) or not re.fullmatch(pattern, value):
                raise ValueError('Invalid pod metadata')
        if profile['transport'] != 'ssh' or profile['host'] is not None or profile['port'] is not None:
            raise ValueError('Pod execution requires SSH and local pod database defaults')
    for key in FIELDS - {'port'}:
        value = profile[key]
        if key == 'host' and value is None:
            continue
        if not isinstance(value, str) or not value or any(c in value for c in '\0\r\n'):
            raise ValueError('Invalid private DB metadata')
    if profile['transport'] not in ('deferred-cloud', 'sandbox', 'ssh'):
        raise ValueError('Unapproved DB transport')
    if profile['port'] is not None and (type(profile['port']) is not int or not 1 <= profile['port'] <= 65535):
        raise ValueError('Invalid DB port')
    if not re.fullmatch(r'work/database/[a-z0-9][a-z0-9_-]*/password', profile['pass_entry']):
        raise ValueError('Invalid opaque password-store reference')
    return profile


def load_profiles(path, home=None):
    home = Path(home or Path.home())
    root = (home / '.private_work_db').resolve()
    actual = Path(path).resolve()
    public_roots = {(home / '.stowed').resolve()}
    if PUBLIC_ROOT is not None:
        public_roots.add(PUBLIC_ROOT)
    if actual.parent != root or any(public in actual.parents for public in public_roots):
        raise ValueError('DB settings must live in the private directory, not public Git')
    for p, mask in [(root, 0o077), (actual, 0o077)]:
        info = p.stat()
        if info.st_uid != os.getuid() or info.st_mode & mask:
            raise ValueError('Private DB settings require owner-only permissions')
    try:
        data = json.loads(actual.read_text())
    except (OSError, ValueError) as error:
        raise ValueError('Private DB settings missing or malformed') from error
    if not isinstance(data, dict) or data.get('schema') != 1 or not isinstance(data.get('profiles'), dict):
        raise ValueError('Unsupported private DB settings')
    for name, profile in data['profiles'].items():
        if not re.fullmatch('[A-Za-z0-9_.-]{1,64}', name):
            raise ValueError('Invalid opaque DB profile identifier')
        validate_profile(profile)
    return data['profiles']


def environment_blob(profile, password):
    validate_profile(profile)
    if not isinstance(password, str) or not password or len(password) > 8192 or any(c in password for c in '\0\r\n'):
        raise ValueError('Unsupported password format')
    environment = {'PGUSER': profile['user'], 'PGDATABASE': profile['database'], 'PGPASSWORD': password}
    if profile['host'] is not None:
        environment['PGHOST'] = profile['host']
    if profile['port'] is not None:
        environment['PGPORT'] = str(profile['port'])
    text = ''.join('export ' + key + '=' + shlex.quote(value) + '\n' for key, value in environment.items())
    return {'kind': 'blob', 'format': 'environment', 'data': base64.b64encode(text.encode()).decode()}


def prepare_delivery(profile, fetch, deliver=None):
    validate_profile(profile)
    # No secret is fetched until a separately approved sandbox adapter is supplied.
    if profile['transport'] != 'sandbox' or deliver is None:
        raise RuntimeError('DB transport is deferred; no credential was retrieved')
    payload = environment_blob(profile, fetch(profile['pass_entry']))
    deliver(payload)
