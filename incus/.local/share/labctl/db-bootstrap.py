#!/usr/bin/env python3
"""Fail-closed monorepo DB bootstrap without modifying application sources."""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

DOCKER = '/usr/bin/docker'


def load_spec(path=None):
    """Deployment identifiers belong in private configuration, never defaults."""
    if path is not None:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('schema configuration must be a private regular file owned by this user')
        data = path.read_text()
    else:
        data = os.environ.get('LABCTL_DB_READINESS_JSON', '')
    if not data or len(data) > 16384:
        raise ValueError('a bounded private DB readiness specification is required')
    try:
        spec = json.loads(data)
    except ValueError as error:
        raise ValueError('invalid private DB readiness JSON') from error
    keys = {'container', 'database', 'role', 'relations', 'migration_prefixes'}
    if not isinstance(spec, dict) or set(spec) != keys:
        raise ValueError('DB readiness specification has missing or unsupported fields')
    identifier = r'[A-Za-z_][A-Za-z0-9_]*'
    for key in ('container', 'database', 'role'):
        pattern = r'[A-Za-z0-9][A-Za-z0-9_.-]*' if key == 'container' else identifier
        if not isinstance(spec[key], str) or not re.fullmatch(pattern, spec[key]):
            raise ValueError('invalid DB readiness target identifier')
    relations = spec['relations']
    prefixes = spec['migration_prefixes']
    if (not isinstance(relations, dict) or not 1 <= len(relations) <= 64
            or any(not re.fullmatch(identifier, name) or kind not in ('table', 'view')
                   for name, kind in relations.items())):
        raise ValueError('invalid required relation specification')
    if (not isinstance(prefixes, list) or not 1 <= len(prefixes) <= 32
            or any(not isinstance(name, str) or not re.fullmatch(identifier, name) for name in prefixes)):
        raise ValueError('invalid migration prefix specification')
    return spec


def docker(args, **kwargs):
    return subprocess.run([DOCKER, *args], **kwargs)


def run_image_index(args):
    """Recognize supported run options; never guess past an unknown option."""
    valued = {'-e', '--env', '-v', '--volume', '--mount', '--name', '--network', '--user',
              '-u', '--entrypoint', '-w', '--workdir', '-p', '--publish', '--env-file', '--label'}
    flags = {'--rm', '-i', '-t', '-it', '-d', '--detach', '--init', '--read-only', '--privileged'}
    index = 1
    while index < len(args):
        value = args[index]
        if value in valued:
            index += 2
        elif value in flags or value.startswith('--') and '=' in value:
            index += 1
        elif value.startswith('-'):
            raise ValueError('unsupported Docker run option; refusing an unguarded DB operation')
        else:
            return index
    raise ValueError('missing Docker run image')


def guarded_arguments(args, runtime):
    args = list(args)
    if not args or args[0] != 'run':
        return args
    index = run_image_index(args)
    image = args[index]
    if 'liquibase' in image.lower():
        # Public helper code only, never credential values. A read-only bind
        # replaces the inaccessible root:0700 copy without changing the image.
        result = docker(['run', '--rm', '--user', '0', '--entrypoint', '/bin/cat', image,
                         '/liquibase/decrypt_credentials.sh'], capture_output=True)
        if result.returncode or not result.stdout:
            raise ValueError('could not obtain the migration credential helper')
        digest = hashlib.sha256(result.stdout).hexdigest()
        helper = runtime / (digest + '.sh')
        if helper.is_symlink():
            raise ValueError('unsafe runtime helper path')
        if helper.exists():
            if helper.read_bytes() != result.stdout:
                raise ValueError('runtime helper content changed')
        else:
            helper.write_bytes(result.stdout)
            helper.chmod(0o444)
        extra = ['--mount', f'type=bind,src={helper},dst=/liquibase/decrypt_credentials.sh,readonly',
                 '-e', 'SHELLOPTS=errexit:pipefail', '-e', 'JAVA_HOME=']
        args[index:index] = extra
        index += len(extra)
    if 'psql' in args[index + 1:]:
        command = args.index('psql', index + 1)
        args.insert(command + 1, '--set=ON_ERROR_STOP=1')
    return args


def schema_check(container, database, spec):
    relations, prefixes = spec['relations'], spec['migration_prefixes']
    query = '''WITH required AS (SELECT key AS name, value AS kind FROM jsonb_each_text(:'relations'::jsonb))
SELECT 'relation|' || name || '|' || EXISTS(SELECT FROM pg_class WHERE oid=to_regclass(format('%I.%I','public',name))
AND ((kind='table' AND relkind IN ('r','p')) OR (kind='view' AND relkind='v'))) FROM required;
WITH families AS (SELECT jsonb_array_elements_text(:'prefixes'::jsonb) AS name)
SELECT 'migration|' || name || '|' || (SELECT count(*) FROM public.databasechangelog WHERE split_part(filename, '/', 1) = name) FROM families;
WITH required AS (SELECT jsonb_object_keys(:'relations'::jsonb) AS name),
rights AS (SELECT required.name, CASE WHEN c.relkind IN ('r','p') THEN ARRAY['SELECT','INSERT','UPDATE','DELETE'] ELSE ARRAY['SELECT'] END AS privileges
FROM required JOIN pg_class c ON c.oid=to_regclass(format('%I.%I','public',required.name)))
SELECT 'permission|' || name || '|' || bool_and(has_table_privilege(:'role',format('%I.%I','public',name),privilege))
FROM rights CROSS JOIN LATERAL unnest(privileges) AS privilege GROUP BY name;
'''
    result = docker(['exec', '-i', '-u', 'postgres', container, 'psql', '-X', '-v', 'ON_ERROR_STOP=1',
                     '-v', 'relations=' + json.dumps(relations), '-v', 'prefixes=' + json.dumps(prefixes),
                     '-v', 'role=' + spec['role'],
                     '-U', 'postgres', '-d', database, '-At', '-f', '-'], input=query, capture_output=True, text=True)
    if result.returncode:
        raise ValueError('DB schema readiness query failed; provider output withheld')
    rows = {tuple(row.split('|')[:2]): row.split('|')[-1] for row in result.stdout.splitlines() if row.count('|') == 2}
    if any(rows.get(('relation', name)) != 'true' for name in relations):
        raise ValueError('DB schema is incomplete: required relations are missing')
    if any(not re.fullmatch(r'[1-9][0-9]*', rows.get(('migration', name), '')) for name in prefixes):
        raise ValueError('DB schema is incomplete: required migration families are missing')
    if any(rows.get(('permission', name)) != 'true' for name in relations):
        raise ValueError('DB schema is incomplete: application role privileges are missing')
    print('DB schema ready: required relations, migration families and application privileges verified.', flush=True)


def run_bootstrap(command, container, database, spec):
    if not command:
        raise ValueError('a bootstrap command is required after --')
    with tempfile.TemporaryDirectory(prefix='labctl-db-') as name:
        runtime = Path(name)
        runtime.chmod(0o700)
        env = dict(os.environ, LABCTL_DB_GUARD=str(Path(__file__).resolve()), LABCTL_DB_RUNTIME=name,
                   MAKEFLAGS=(os.environ.get('MAKEFLAGS', '') + ' SHELL=/bin/bash').strip(),
                   LABCTL_DB_READINESS_JSON=json.dumps(spec))
        # Exported shell options/functions reach Make recipes and the legacy runner's
        # Bash shebang. Do not enable nounset in legacy upstream shell scripts.
        script = '''set +x
set +u
set -e -o pipefail
export SHELLOPTS
docker(){ /usr/bin/python3 "$LABCTL_DB_GUARD" proxy -- "$@"; }
export -f docker
exec "$@"
'''
        if Path(command[0]).name in ('make', 'gmake'):
            command = [*command, 'SHELL=/bin/bash']
        result = subprocess.run(['/bin/bash', '-e', '-o', 'pipefail', '-c', script, 'labctl-db', *command], env=env)
        if result.returncode:
            return result.returncode
        schema_check(container, database, spec)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    run = modes.add_parser('run')
    check = modes.add_parser('check')
    proxy = modes.add_parser('proxy')
    specification = modes.add_parser('spec')
    specification.add_argument('--file', required=True, type=Path)
    for mode in (run, check):
        mode.add_argument('--container')
        mode.add_argument('--database')
        mode.add_argument('--config', type=Path)
    for mode in (run, proxy):
        mode.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = getattr(args, 'command', [])
    command = command[1:] if command[:1] == ['--'] else command
    try:
        if args.mode == 'proxy':
            runtime = Path(os.environ['LABCTL_DB_RUNTIME'])
            if not runtime.is_dir() or runtime.is_symlink() or runtime.stat().st_uid != os.getuid():
                raise ValueError('unsafe DB guard runtime directory')
            return docker(guarded_arguments(command, runtime)).returncode
        if args.mode == 'spec':
            print(json.dumps(load_spec(args.file), separators=(',', ':')))
            return 0
        spec = load_spec(args.config)
        container = args.container or spec['container']
        database = args.database or spec['database']
        if args.mode == 'check':
            schema_check(container, database, spec)
            return 0
        return run_bootstrap(command, container, database, spec)
    except (OSError, ValueError, KeyError) as error:
        detail = str(error) if isinstance(error, ValueError) else 'local runtime or private configuration unavailable'
        print(f'Error: DB bootstrap guard: {detail}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
