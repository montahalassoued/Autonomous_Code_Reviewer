from types import SimpleNamespace

from tools import github_tools


def test_default_branch_revision_uses_the_repo_default_branch(monkeypatch):
    requested_repositories = []
    requested_branches = []
    repo = SimpleNamespace(
        default_branch="trunk",
        get_branch=lambda name: requested_branches.append(name) or SimpleNamespace(
            commit=SimpleNamespace(sha="a" * 40),
        ),
    )
    client = SimpleNamespace(
        get_repo=lambda name: requested_repositories.append(name) or repo,
    )
    monkeypatch.setattr(github_tools, "_build_github_client", lambda: client)

    revision = github_tools.get_default_branch_revision("owner/repository")

    assert revision == ("trunk", "a" * 40)
    assert requested_repositories == ["owner/repository"]
    assert requested_branches == ["trunk"]
