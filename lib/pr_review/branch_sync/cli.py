from .core import Refusal, list_models, publish_prepared, retry_command, sync
import argparse
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description="Sync a GitHub PR with its base.", allow_abbrev=False,
        epilog="A PR that rebases cleanly is rebased. Otherwise the fixer model merges the base into the PR head in "
               "one merge commit, pr-review reruns its checks (override with SYNC_PR_PR_REVIEW), and both reviewers "
               "judge only the resolution (git show --remerge-diff). A rejection gets one same-session correction. "
               "Non-blocking follow-ups are posted as a PR comment when the candidate is published. Use --no-push "
               "to prepare and inspect a checkout, then --push CHECKOUT to publish it. Logs are retained under "
               "the checkout's .git/merge-attempt-*.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("pr", type=int, nargs="?")
    action.add_argument("--retry-review", metavar="CHECKOUT",
                        help="rerun reviewers that failed or timed out and finish the sync locally")
    action.add_argument("--push", metavar="CHECKOUT", nargs="?", const=".",
                        help="publish a checkout prepared by --no-push (default: current directory) "
                             "and post its review follow-ups")
    action.add_argument("--list-models", action="store_true", help="list available MODEL:EFFORT choices")
    parser.add_argument("--fixer", metavar="MODEL:EFFORT", help="conflict resolution model (default: first reviewer)")
    parser.add_argument("--no-push", action="store_true", help="prepare the sync locally and retain the checkout for --push")
    parser.add_argument("--force", action="store_true", help="allow syncing a PR authored by another account")
    parser.add_argument("-R", "--repo", metavar="OWNER/REPO", help="repository of the PR (default: as gh resolves it)")
    parser.add_argument("--reviewer", action="append", metavar="MODEL:EFFORT",
                        help="supply twice, or set SYNC_PR_REVIEWER_1 and SYNC_PR_REVIEWER_2")
    try:
        args = parser.parse_args()
        if args.retry_review:
            if args.reviewer or args.repo or args.fixer:
                parser.error("--retry-review uses the saved reviewer and fixer settings")
            retry_command(args.retry_review, args)
        elif args.push is not None:
            if args.no_push or args.reviewer or args.repo or args.fixer:
                parser.error("--push accepts only the retained checkout and optional --force")
            publish_prepared(Path(args.push).resolve(), args.force)
        elif args.list_models:
            if args.repo or args.reviewer or args.force or args.no_push or args.fixer:
                parser.error("sync options require a PR number")
            list_models()
        else:
            sync(args)
    except (Refusal, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error) or "PR update failed")
