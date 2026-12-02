"""Add curated public Zsh defaults to a guest, leaving host configuration alone."""
import argparse
import os
import re
from pathlib import Path

BASH_BLOCK = '''
# labctl default interactive shell
if [[ $- == *i* && ${LABCTL_FORCE_BASH:-0} != 1 && -x /usr/bin/zsh ]]; then
  exec /usr/bin/zsh -l
fi'''


def render_starship(source: str) -> str:
    settings = {'success_symbol': '[❯](peach)', 'error_symbol': '[❯](peach)', 'vimcmd_symbol': '[❮](rosewater)'}
    output = []
    section = ''
    found = set()
    global_format = False
    container_header = None
    container_found = set()
    container_values = {
        'format': "format = 'via [$symbol Incus]($style) '\n",
        'symbol': 'symbol = "󰆧"\n',
        'style': 'style = "bold maroon"\n',
    }
    for line in source.splitlines(keepends=True):
        if line.startswith('['):
            section = line.strip()
            if section == '[container]':
                container_header = len(output)
        if not section and re.match(r'^format\s*=', line):
            if global_format:
                raise ValueError('Duplicate Starship prompt format')
            global_format = True
            line = 'format = "$directory$fill$all$container${time}$cmd_duration$line_break$character"\n'
        container_match = re.match(r'^(format|symbol|style)\s*=', line)
        if section == '[container]' and container_match:
            key = container_match.group(1)
            if key in container_found:
                raise ValueError('Duplicate Starship container setting')
            container_found.add(key)
            line = container_values[key]
        match = re.match(r'^(success_symbol|error_symbol|vimcmd_symbol)\s*=', line)
        if section == '[character]' and match:
            key = match.group(1)
            if key in found:
                raise ValueError('Duplicate Starship character setting')
            found.add(key)
            line = key + ' = "' + settings[key] + '"\n'
        output.append(line)
    if found != set(settings) or not global_format:
        raise ValueError('Expected declared Starship character settings and prompt format')
    missing = ''.join(value for key, value in container_values.items() if key not in container_found)
    if container_header is None:
        output.append('\n[container]\n' + missing)
    elif missing:
        output.insert(container_header + 1, missing)
    return ''.join(output)


def safe_path(root: Path, path: Path) -> None:
    if '..' in path.parts or path != root and root not in path.resolve().parents:
        raise ValueError('Guest installation path escapes root')
    for item in [path, *path.parents]:
        if item == root:
            break
        if item.is_symlink():
            raise ValueError('Symlink installation target refused')


def install(root: Path, payload: Path, starship: Path) -> None:
    root = root.resolve()
    real = root == Path('/')
    if real:
        marker = Path('/run/systemd/container')
        if os.geteuid() != 0 or not marker.is_file() or marker.read_text().strip() != 'lxc':
            raise ValueError('Real installation requires an Incus/LXC guest root')
    homes = {root / 'root': (0, 0), root / 'etc/skel': (0, 0)}
    passwd = root / 'etc/passwd'
    if passwd.is_file():
        for line in passwd.read_text().splitlines():
            fields = line.split(':')
            if len(fields) == 7 and fields[2].isdigit() and fields[3].isdigit() and int(fields[2]) >= 1000 and fields[5].startswith('/home/') and fields[6].endswith(('/bash', '/zsh')):
                homes[root / fields[5].lstrip('/')] = (int(fields[2]), int(fields[3]))
    base = root / 'usr/local/share/labctl/zsh'
    contents = {'zshrc': (payload / 'zshrc').read_bytes(), 'zprofile': (payload / 'zprofile').read_bytes(), 'starship.toml': render_starship(starship.read_text()).encode()}
    paths = [base / name for name in contents] + [home / name for home in homes for name in ['.bashrc', '.zshrc', '.zprofile']]
    for path in paths:
        safe_path(root, path)
    for name, data in contents.items():
        path = base / name
        if path.exists() and path.read_bytes() != data:
            raise ValueError('Different installed payload requires explicit upgrade')
    base.mkdir(parents=True, exist_ok=True)
    for name, data in contents.items():
        path = base / name
        path.write_bytes(data)
        path.chmod(0o644)
    for home, owner in homes.items():
        home.mkdir(parents=True, exist_ok=True)
        for name, block in [('.bashrc', BASH_BLOCK), ('.zshrc', '\n# labctl guest zshrc\nsource /usr/local/share/labctl/zsh/zshrc'), ('.zprofile', '\n# labctl guest zprofile\nsource /usr/local/share/labctl/zsh/zprofile')]:
            path = home / name
            existed = path.exists()
            text = path.read_text() if existed else ''
            marker = block.strip().splitlines()[0]
            if marker not in text:
                path.write_text(text + block + '\n')
                if real and not existed:
                    os.chown(path, *owner)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('/'))
    parser.add_argument('--payload', type=Path, required=True)
    parser.add_argument('--starship', type=Path, required=True)
    args = parser.parse_args()
    try:
        install(args.root, args.payload, args.starship)
    except (OSError, ValueError):
        parser.exit(1, 'Guest Zsh installation failed; private/independent settings preserved.\n')


if __name__ == '__main__':
    main()
