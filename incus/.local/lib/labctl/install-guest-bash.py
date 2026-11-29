"""Add a public-safe interactive Bash payload to a guest, never a host shell."""
import argparse
import os
from pathlib import Path

BLOCK = '\n# labctl interactive bash\n[[ ! -r /usr/local/share/labctl/bash/interactive.bash ]] || source /usr/local/share/labctl/bash/interactive.bash\n'


def safe_path(root: Path, path: Path) -> None:
    if '..' in path.parts or path != root and root not in path.resolve().parents:
        raise ValueError('Guest path escapes installation root')
    for item in [path, *path.parents]:
        if item == root:
            break
        if item.is_symlink():
            raise ValueError('Symlink guest installation target refused')


def install(root: Path, payload: Path) -> None:
    root = root.resolve()
    if root == Path('/'):
        marker = Path('/run/systemd/container')
        if os.geteuid() != 0 or not marker.is_file() or marker.read_text().strip() != 'lxc':
            raise ValueError('Real installation requires an Incus/LXC guest root')
    destination = root / 'usr/local/share/labctl/bash/interactive.bash'
    targets = [root / 'root/.bashrc', root / 'etc/skel/.bashrc']
    passwd = root / 'etc/passwd'
    if passwd.is_file():
        for line in passwd.read_text().splitlines():
            fields = line.split(':')
            if len(fields) == 7 and fields[2].isdigit() and int(fields[2]) >= 1000 and fields[5].startswith('/home/') and fields[6].endswith('/bash'):
                targets.append(root / fields[5].lstrip('/') / '.bashrc')
    for path in [destination, *targets]:
        safe_path(root, path)
    content = payload.read_bytes()
    if destination.exists() and destination.read_bytes() != content:
        raise ValueError('Different installed payload requires explicit upgrade approval')
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    destination.chmod(0o644)
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text() if path.exists() else ''
        if '# labctl interactive bash' not in text:
            path.write_text(text + BLOCK)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('/'))
    parser.add_argument('--payload', type=Path, required=True)
    args = parser.parse_args()
    try:
        install(args.root, args.payload)
    except (OSError, ValueError):
        parser.exit(1, 'Guest Bash installation failed; targets were not replaced.\n')


if __name__ == '__main__':
    main()
