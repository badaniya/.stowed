"""Check Loggo's RAM-input invocation; not a general shell security policy."""
import re
import shlex
import sys
from pathlib import Path


def validate(command):
    if not command.strip() or len(command) > 16384:
        raise ValueError('Invalid monitor command')
    # Preserve quoted arguments and separate operators without executing command text.
    parser = shlex.shlex(command, posix=True, punctuation_chars=True)
    parser.whitespace_split = True
    parser.commenters = ''
    tokens = list(parser)
    loggo = [index for index, value in enumerate(tokens) if Path(value).name == 'loggo']
    if not loggo and re.search(r'\bloggo\s', command):
        raise ValueError('Nested Loggo invocation cannot be validated')
    for index in loggo:
        if index == 0 or Path(tokens[index - 1]).name != 'labctl-with-inputs':
            raise ValueError('Loggo requires the memory wrapper')
        arguments = []
        for value in tokens[index + 1:]:
            if value in ['|', '||', '&&', ';', '&']:
                break
            arguments.append(value)
        template = None
        for offset, value in enumerate(arguments):
            if value in ['-t', '--template'] and offset + 1 < len(arguments):
                template = arguments[offset + 1]
            elif value.startswith('--template='):
                template = value.split('=', 1)[1]
        if template != '{template}':
            raise ValueError('Loggo requires an anonymous template placeholder')


def main():
    try:
        validate(sys.stdin.read(16385))
    except ValueError:
        print("Invalid Monitor input: use labctl-with-inputs loggo stream -t '{template}'; private command details suppressed.", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
