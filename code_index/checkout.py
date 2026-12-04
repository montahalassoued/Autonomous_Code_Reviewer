import base64
import os
import re
import shutil
import stat
from pathlib import Path

import git


GITHUB_HTTPS = "https://github.com/"
REPO_FULL_NAME = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


def git_auth_environment(repo_url: str, token: str | None = None) -> dict[str, str]:
    token = (token if token is not None else os.environ.get("GITHUB_TOKEN", "")).strip()
    if not token or not repo_url.startswith(GITHUB_HTTPS):
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{GITHUB_HTTPS}.extraheader",
        "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic " + basic,
    }


def checkout_commit(repo_full_name: str, sha: str, checkouts_root: str, token: str | None = None,
                    remote_url: str | None = None) -> str:
    if not REPO_FULL_NAME.fullmatch(repo_full_name) or ".." in repo_full_name:
        raise ValueError(f"not a GitHub owner/repo name: {repo_full_name!r}")
    if not COMMIT_SHA.fullmatch(sha):
        raise ValueError(f"not a commit sha: {sha!r}")
    owner, name = repo_full_name.split("/", 1)
    path = os.path.join(checkouts_root, owner, name, sha)
    repo_url = remote_url or f"{GITHUB_HTTPS}{repo_full_name}.git"
    if os.path.isdir(os.path.join(path, ".git")):
        repo = git.Repo(path)
    else:
        repo = git.Repo.init(path)
        repo.create_remote("origin", repo_url)
    with repo.git.custom_environment(**git_auth_environment(repo_url, token)):
        repo.git.fetch("--depth", "1", "--no-tags", "origin", sha)
    repo.git.checkout("--force", "--detach", sha)
    return path


def changed_paths(repo_path: str, before_sha: str, after_sha: str, token: str | None = None) -> list[str]:
    if not COMMIT_SHA.fullmatch(before_sha) or not COMMIT_SHA.fullmatch(after_sha):
        raise ValueError("incremental indexing requires full commit SHAs")
    repo = git.Repo(repo_path)
    remote_url = repo.remotes.origin.url
    with repo.git.custom_environment(**git_auth_environment(remote_url, token)):
        repo.git.fetch("--depth", "1", "--no-tags", "origin", before_sha)
    changed = repo.git.diff("-z", "--name-only", "--no-renames", before_sha, after_sha)
    return [path for path in changed.split("\0") if path]


def remove_checkout(path: Path) -> None:
    for folder, _, files in os.walk(path):
        for file_name in files:
            os.chmod(os.path.join(folder, file_name), stat.S_IWRITE)
    shutil.rmtree(path, ignore_errors=True)
