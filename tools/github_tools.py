from dataclasses import dataclass

from github import Github

from tools.github_auth import bot_login, github_client

from review.safety.output_sanitizer import fit_comment


# Hidden HTML comment that tags the bot's summary so a retry can find and edit it.
SUMMARY_MARKER = "<!-- acr:summary -->"
DIFF_FILE_HEADER = "diff --git "


# The current job's client: the GitHub App installation's token, or GITHUB_TOKEN (tools/github_auth.py).
def _build_github_client() -> Github:
    return github_client()


# True when GitHub lists login as a collaborator of the repo (owners and org members with access included).
def is_collaborator(repo_full_name: str, login: str) -> bool:
    repo = _build_github_client().get_repo(repo_full_name, lazy=True)  # lazy: one API call, not two
    return repo.has_in_collaborators(login)


# The pull request's state ("open" or "closed") and current head commit, to drop stale reviews.
def get_pull_request_head(repo_full_name: str, pr_number: int) -> tuple[str, str]:
    pull_request = _build_github_client().get_repo(repo_full_name, lazy=True).get_pull(pr_number)
    return pull_request.state, pull_request.head.sha


# The repo's default branch and its current commit, used to keep structural context fresh.
def get_default_branch_revision(repo_full_name: str) -> tuple[str, str]:
    repo = _build_github_client().get_repo(repo_full_name)
    branch_name = repo.default_branch
    branch = repo.get_branch(branch_name)
    return branch_name, branch.commit.sha


# A pull request's unified diff, and the files GitHub sent without a patch (binary, or too large to diff).
@dataclass(frozen=True)
class PullRequestDiff:
    text: str
    files_without_patch: tuple[str, ...] = ()


# Fetches the unified diff for a pull request.
def get_pr_diff(repo_full_name: str, pr_number: int) -> PullRequestDiff:
    client = _build_github_client()
    repo = client.get_repo(repo_full_name)
    pull_request = repo.get_pull(pr_number)
    return _diff_of_files(pull_request.get_files())


# A push's diff: base_sha..head_sha, or the head commit alone when the push created the branch (base is 40 zeros).
def get_push_diff(repo_full_name: str, base_sha: str, head_sha: str) -> PullRequestDiff:
    repo = _build_github_client().get_repo(repo_full_name)
    if not base_sha or set(base_sha) == {"0"}:
        return _diff_of_files(repo.get_commit(head_sha).files)
    return _diff_of_files(repo.compare(base_sha, head_sha).files)


# The unified diff of GitHub file objects (a pull request's, a commit's or a comparison's), files without a patch apart.
def _diff_of_files(files) -> PullRequestDiff:
    diff_parts, without_patch = [], []
    for file in files:
        name = file.filename
        if not file.patch:
            without_patch.append(name)
            continue
        diff_parts.append(f"{DIFF_FILE_HEADER}a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n{file.patch}")

    return PullRequestDiff("\n".join(diff_parts), tuple(without_patch))


# The files of a diff built by get_pr_diff; a patch line never starts with "diff --git".
def changed_files_in_diff(diff: str) -> list[str]:
    return [line.rsplit(" b/", 1)[-1] for line in diff.splitlines() if line.startswith(DIFF_FILE_HEADER)]


# A push review on the pushed commit, edited if the bot already commented there: a retry after a post never duplicates it.
def post_commit_comment(repo_full_name: str, sha: str, markdown: str) -> None:
    body = fit_comment(markdown if markdown.startswith(SUMMARY_MARKER) else f"{SUMMARY_MARKER}\n{markdown}")
    client = _build_github_client()
    commit = client.get_repo(repo_full_name).get_commit(sha)
    own_login = bot_login(client)
    for comment in commit.get_comments():
        if (comment.body or "").startswith(SUMMARY_MARKER + "\n") and comment.user.login == own_login:
            comment.edit(body)
            return
    commit.create_comment(body)


# Creates the review summary comment, or edits it if one already exists.
def upsert_summary_comment(repo_full_name: str, pr_number: int, markdown: str) -> None:
    body = fit_comment(markdown if markdown.startswith(SUMMARY_MARKER) else f"{SUMMARY_MARKER}\n{markdown}")
    if not body.startswith(SUMMARY_MARKER):
        body = f"{SUMMARY_MARKER}\n{body}"

    client = _build_github_client()
    repo = client.get_repo(repo_full_name)
    pull_request = repo.get_pull(pr_number)
    own_login = bot_login(client)

    for comment in pull_request.get_issue_comments():
        # Only a comment that starts with the marker is ours: LLM text quoting it elsewhere never matches.
        if (comment.body or "").startswith(SUMMARY_MARKER + "\n") and comment.user.login == own_login:
            comment.edit(body)
            return

    pull_request.create_issue_comment(body)
