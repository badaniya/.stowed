#!/usr/bin/env python3
"""Install receipt-managed public labctl helpers in an Incus/LXC guest."""
import argparse
import hashlib
import re
import shlex
import subprocess
from pathlib import Path


def ensure_helper(project, instance, name='pane-shell'):
    if name not in ('pane-shell', 'kafka-infra', 'db-bootstrap', 'review-dependencies'):
        raise ValueError('Invalid helper name')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', project) or not re.fullmatch(r'[a-z0-9][a-z0-9-]*', instance):
        raise ValueError('Invalid guest identity')
    source = Path(__file__).resolve().parents[2] / ('share/labctl/' + name + '.py')
    payload = source.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    code = '''from pathlib import Path
import os,sys,hashlib,tempfile
assert os.geteuid()==0 and Path('/run/systemd/container').read_text().strip()=='lxc'
data=sys.stdin.buffer.read();assert hashlib.sha256(data).hexdigest()==DIGEST
p=Path('/usr/local/bin/labctl-pane-shell');receipt=Path('/usr/local/share/labctl/pane-shell.sha256')
assert not p.is_symlink() and not receipt.is_symlink()
if p.exists():
 actual=hashlib.sha256(p.read_bytes()).hexdigest()
 if actual==DIGEST:raise SystemExit(0)
 assert receipt.is_file() and receipt.read_text().strip()==actual,'independent guest helper preserved'
for path,content,mode in [(p,data,0o755),(receipt,(DIGEST+'\\n').encode(),0o644)]:
 path.parent.mkdir(parents=True,exist_ok=True)
 fd,name=tempfile.mkstemp(prefix='.pane-helper-',dir=path.parent)
 try:
  with os.fdopen(fd,'wb') as f:f.write(content);f.flush();os.fsync(f.fileno())
  os.chmod(name,mode);os.replace(name,path)
 finally:
  if os.path.exists(name):os.unlink(name)
'''.replace('DIGEST', repr(digest)).replace('pane-shell', name)
    command = shlex.join(['incus', '--project', project, 'exec', instance, '--', 'python3', '-c', code])
    result = subprocess.run(['sg', 'incus-admin', '-c', command], input=payload, capture_output=True)
    if result.returncode:
        raise RuntimeError('Guest helper install failed; independent files preserved, output withheld')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--instance', required=True)
    parser.add_argument('--helper', required=True, choices=('pane-shell', 'kafka-infra', 'db-bootstrap', 'review-dependencies'))
    args = parser.parse_args()
    try:
        ensure_helper(args.project, args.instance, args.helper)
    except (OSError, ValueError, RuntimeError):
        parser.exit(1, 'Guest helper unavailable; stack command not submitted.\n')


if __name__ == '__main__':
    main()
