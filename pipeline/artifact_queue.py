"""Keeps the videos saved on GitHub (run artifacts) as a queue: first in, first out.

Before today's video is saved, the oldest saved videos are deleted until the newest `github.keep_videos`
(today's included) fit within `github.storage_mb`. A free private repository has 500 MB of storage, and a
full storage would stop new videos from being saved.

Run in GitHub Actions, with the files about to be saved:
    python -m pipeline.artifact_queue output/<date>/final_master.mp4 output/<date>/post.txt
It needs GH_TOKEN (the workflow's token, with `actions: write`) and GITHUB_REPOSITORY, which GitHub sets.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import requests

log = logging.getLogger("pipeline.artifact_queue")

PREFIX = "video-"  # only the daily video backups are queued; other artifacts (notes) are left alone


def plan(artifacts: list[dict], new_bytes: int, keep: int, budget_bytes: float) -> tuple[list[dict], int]:
    """The saved videos to delete, oldest first, so that today's video makes at most `keep` and everything
    fits in `budget_bytes`. Returns (to_delete, total bytes after saving today's video)."""
    live = [a for a in artifacts if not a.get("expired")]
    videos = sorted((a for a in live if a.get("name", "").startswith(PREFIX)),
                    key=lambda a: (a.get("created_at") or "", a.get("id", 0)))
    total = sum(int(a.get("size_in_bytes") or 0) for a in live) + new_bytes
    drop = []
    while videos and (len(videos) >= max(1, keep) or total > budget_bytes):
        a = videos.pop(0)
        drop.append(a)
        total -= int(a.get("size_in_bytes") or 0)
    return drop, total


class GitHubArtifacts:
    def __init__(self, token: str, repo: str, api: str = "https://api.github.com"):
        self.base = f"{api.rstrip('/')}/repos/{repo}/actions/artifacts"
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})

    def list(self) -> list[dict]:
        out, page = [], 1
        while True:
            r = self.s.get(self.base, params={"per_page": 100, "page": page}, timeout=60)
            r.raise_for_status()
            batch = r.json().get("artifacts") or []
            out += batch
            if len(batch) < 100:
                return out
            page += 1

    def delete(self, artifact_id: int) -> None:
        r = self.s.delete(f"{self.base}/{artifact_id}", timeout=60)
        if r.status_code not in (204, 404):  # 404: already gone
            r.raise_for_status()


def make_room(cfg: dict, files: list[Path], gh: GitHubArtifacts) -> list[dict]:
    g = cfg.get("github") or {}
    keep = int(g.get("keep_videos", 5))
    budget = float(g.get("storage_mb", 400)) * 1e6
    new_bytes = sum(f.stat().st_size for f in files if f.exists())
    drop, total = plan(gh.list(), new_bytes, keep, budget)
    for a in drop:
        gh.delete(a["id"])
        log.info("Deleted the oldest saved video %s (%.0f MB, saved %s)", a.get("name"),
                 int(a.get("size_in_bytes") or 0) / 1e6, (a.get("created_at") or "")[:10])
    log.info("Saved videos after today's: %.0f MB of the %.0f MB allowed (newest %d kept)",
             total / 1e6, budget / 1e6, keep)
    if total > budget:
        log.warning("Today's video alone is bigger than github.storage_mb; saving it may fail (delivery is not "
                    "affected)")
    return drop


def main(argv: list[str]) -> int:
    from .config import load_config, setup_logging

    setup_logging()
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        log.error("GH_TOKEN and GITHUB_REPOSITORY must be set (this runs inside GitHub Actions)")
        return 2
    gh = GitHubArtifacts(token, repo, os.environ.get("GITHUB_API_URL", "https://api.github.com"))
    make_room(load_config(), [Path(a) for a in argv], gh)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
