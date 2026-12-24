"""Rebuild an evaluation PR on the pinned target commit.

    python -m evals.prs.make_pr PR01 --out logs/evals/PR01

The output is a clone of the target repo with the PR on branch eval/<id>. It never
contains truth.yaml. The same patch always produces the same head SHA.
"""

import argparse
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

TARGET_URL = "https://github.com/Amandela1/fastapi-ecommerce-api.git"
BASE_SHA = "be4fb1e300d51fcc693e526193cad84c901356a6"
PRS = Path(__file__).resolve().parent
DEFAULT_TARGET = Path("logs/evals/target.git")
# Ignore the user's Git settings (line endings, hooks, signing, diff format) and fix the commit metadata.
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "eval", "GIT_AUTHOR_EMAIL": "eval@example.invalid",
    "GIT_AUTHOR_DATE": "2026-12-01T00:00:00Z",
    "GIT_COMMITTER_NAME": "eval", "GIT_COMMITTER_EMAIL": "eval@example.invalid",
    "GIT_COMMITTER_DATE": "2026-12-01T00:00:00Z",
}


@dataclass(frozen=True)
class BuiltPR:
    id: str
    repo: Path
    head_sha: str
    diff: str


def git(*args: str | Path, cwd: str | Path | None = None, input_bytes: bytes | None = None) -> str:
    result = subprocess.run(["git", *map(str, args)], cwd=cwd, env=os.environ | GIT_ENV,
                            input=input_bytes, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout.decode("utf-8")


def fetch_target(path: Path = DEFAULT_TARGET) -> Path:
    """Clone the target once. Uses the normal Git settings, which may hold proxy or TLS options."""
    if not path.exists():
        subprocess.run(["git", "clone", "-q", "--bare", TARGET_URL, str(path)], check=True)
    return path


def build_pr(pr_id: str, target: str | Path, out: str | Path, *,
             base: str = BASE_SHA, prs: Path = PRS) -> BuiltPR:
    """Apply the PR's patch to `base` in `out`, a new folder, and return its head commit and diff."""
    out = Path(out).resolve()
    git("clone", "-q", "--no-checkout", Path(target).resolve(), out)
    git("checkout", "-q", "-b", f"eval/{pr_id}", base, cwd=out)
    patch_bytes = (prs / pr_id / "change.patch").resolve().read_bytes().replace(b"\r\n", b"\n")
    git("apply", "--index", "-", cwd=out, input_bytes=patch_bytes)
    git("commit", "-q", "-m", pr_id, cwd=out)
    return BuiltPR(pr_id, out, git("rev-parse", "HEAD", cwd=out).strip(), git("diff", base, "HEAD", cwd=out))


class LocalSource:
    """Read-only stand-in for the GitHub client, so a local review can read whole files at the PR head."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo

    def get_file_content(self, owner: str, repo: str, path: str, ref: str) -> str:
        try:
            return git("show", f"{ref}:{path}", cwd=self.repo)
        except RuntimeError:
            raise ValueError("File not found at this commit") from None

    def get_tree(self, owner: str, repo: str, sha: str) -> dict:
        paths = git("ls-tree", "-r", "-z", "--name-only", sha, cwd=self.repo).split("\0")
        return {"tree": [{"path": path, "type": "blob"} for path in paths if path], "truncated": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pr_id")
    parser.add_argument("--out", type=Path, required=True, help="new folder for the PR's repo")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET, help="bare clone, created if missing")
    parser.add_argument("--diff", type=Path, help="also write the PR diff to this file")
    args = parser.parse_args()
    pr = build_pr(args.pr_id, fetch_target(args.target), args.out)
    if args.diff:
        args.diff.write_text(pr.diff, encoding="utf-8", newline="\n")
    print(f"{pr.id}: {pr.head_sha} in {pr.repo}")


if __name__ == "__main__":
    main()
