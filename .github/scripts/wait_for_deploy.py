"""Wait until the live backend runs the commit that was just deployed.

Run it with the site address and the commit, for example

    python .github/scripts/wait_for_deploy.py https://safe-stride-seven.vercel.app $GITHUB_SHA

Vercel moves the alias as soon as the new deployment is ready, but a warm
instance of the previous deployment can still answer for a short while. The
backend reports the commit it was deployed from at /api/health, so this asks
until that matches and exits with status 1 if it never does.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from typing import Callable

SHORT = 12


def fetch_commit(base: str, timeout: float = 120) -> str | None:
    """Return the commit /api/health reports, or None when it cannot be read."""
    url = f"{base.rstrip('/')}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read() or b"null")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    commit = data.get("commit") if isinstance(data, dict) else None
    return commit if isinstance(commit, str) else None


def wait_for(base: str, commit: str, attempts: int = 30, pause: float = 10,
             fetcher: Callable[[str], str | None] = fetch_commit,
             sleep: Callable[[float], None] = time.sleep) -> bool:
    wanted = commit.strip()[:SHORT]
    if not wanted:
        print("no commit given")
        return False
    for attempt in range(1, attempts + 1):
        seen = fetcher(base)
        if seen == wanted:
            print(f"attempt {attempt}: the backend runs {wanted}")
            return True
        print(f"attempt {attempt}: the backend reports {seen or 'no commit'}, waiting for {wanted}")
        if attempt < attempts:
            sleep(pause)
    return False


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: wait_for_deploy.py SITE_URL COMMIT", file=sys.stderr)
        return 2
    if wait_for(argv[1], argv[2]):
        return 0
    print(f"::error::{argv[1]} never reported commit {argv[2][:SHORT]}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
