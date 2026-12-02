#!/usr/bin/env python3
"""Install the public pane and Kafka infrastructure helpers in a named Incus/LXC guest."""
import argparse
import runpy
from pathlib import Path


def ensure_helper(project, instance, name='pane-shell'):
    installer = Path(__file__).resolve().parents[3] / 'incus/.local/lib/labctl/install-guest-helper.py'
    runpy.run_path(str(installer))['ensure_helper'](project, instance, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--instance', required=True)
    args = parser.parse_args()
    try:
        ensure_helper(args.project, args.instance)
        ensure_helper(args.project, args.instance, 'kafka-infra')
        ensure_helper(args.project, args.instance, 'db-bootstrap')
    except (OSError, ValueError, RuntimeError):
        parser.exit(1, 'Guest pane helper unavailable; no attachment submitted.\n')


if __name__ == '__main__':
    main()
