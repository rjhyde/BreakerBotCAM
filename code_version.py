"""
Which version of the code is running, e.g. "2026-12-31 6d42ece": the date and short id of
the git commit this server was started from. It changes with every update, so nobody has
to remember to raise a number.

CODE_VERSION is read once, at import. After a `git pull` it keeps naming the old code until
the server restarts, which is right: the old code is what is still running.
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _git(root: Path, *args: str) -> str:
    # safe.directory: a Windows service often runs as a different user than the one who
    # cloned the repo, and git refuses to read it otherwise.
    return subprocess.run(
        ['git', '-c', f'safe.directory={root.as_posix()}', *args], cwd=root, check=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding='utf-8', timeout=10).stdout.strip()


def _commit_from_files(root: Path) -> str:
    """The short commit id straight from the .git folder, for when git can't be run."""
    git_dir = root / '.git'
    head = (git_dir / 'HEAD').read_text(encoding='utf-8').strip()
    if head.startswith('ref: '):
        ref = head[len('ref: '):]
        if (git_dir / ref).is_file():
            head = (git_dir / ref).read_text(encoding='utf-8').strip()
        else:
            packed = (git_dir / 'packed-refs').read_text(encoding='utf-8')
            head = next((line.split()[0] for line in packed.splitlines()
                         if line.endswith(f' {ref}')), '')
    return head[:7] if re.fullmatch(r'[0-9a-f]{40,64}', head) else 'unknown'


def read_version(root: Path = ROOT) -> str:
    """Plain ASCII without brackets, because it also goes into G-code comments."""
    # Without this check, git would answer for a repo that merely contains this folder.
    if not (root / '.git').exists():
        return 'unknown'
    try:
        version = _git(root, 'log', '-1', '--abbrev=7', '--date=short', '--format=%cd %h')
        if _git(root, 'status', '--porcelain', '--untracked-files=no'):
            version += ' plus local edits'
        return version
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        return _commit_from_files(root)
    except OSError:
        return 'unknown'


CODE_VERSION = read_version()
