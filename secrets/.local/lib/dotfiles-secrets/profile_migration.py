"""Pure, idempotent migration of the managed shell alias block."""

BEGIN = '# BEGIN DOTFILES PASS AUTO UNLOCK'
END = '# END DOTFILES PASS AUTO UNLOCK'
BLOCK = '\n'.join((
    BEGIN,
    '# Unlock at login through PAM, or on demand through the wrapper; never at shell startup.',
    'alias pass="$HOME/.local/bin/pass-unlocked"',
    END,
))


def migrate_profile(text: str) -> str:
    """Preserve all bytes outside the unique managed block; reject ambiguity."""
    starts, ends = text.count(BEGIN), text.count(END)
    if starts == ends == 0:
        return text + ('' if not text or text.endswith('\n') else '\n') + BLOCK + '\n'
    if starts != 1 or ends != 1 or text.index(BEGIN) > text.index(END):
        raise ValueError('Ambiguous managed profile markers; profile left unchanged')
    start, end = text.index(BEGIN), text.index(END) + len(END)
    if (start and text[start - 1] != '\n') or (end < len(text) and text[end] != '\n'):
        raise ValueError('Managed markers must occupy complete lines')
    return text[:start] + BLOCK + text[end:]
