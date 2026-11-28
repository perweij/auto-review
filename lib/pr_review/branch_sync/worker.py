"""Separate process group for a cancellable protocol operation."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pr_review.branch_sync.core import Refusal, publish_prepared, retry_command, sync


def main():
    action, path = sys.argv[1:]
    directory = Path(path)
    args = SimpleNamespace(**json.load(sys.stdin))
    if action == 'prepare':
        sync(args, retained=directory)
    elif action == 'retry':
        retry_command(directory, args)
    elif action == 'publish':
        publish_prepared(directory, args.force)
    else:
        raise ValueError('Unknown sync operation')


if __name__ == '__main__':
    try:
        main()
    except (Refusal, OSError, ValueError) as exc:
        sys.exit(str(exc))
