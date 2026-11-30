---
name: git-workflow
description: Branch, commit, and pull request workflow for this project. Use before starting work, committing, or pushing.
---

# Git workflow: feature branch and PR

The user wants **feature branches and pull requests** so CI can check changes before merge. Work on a feature branch, not directly on `main`.

## 1. Before starting

```bash
git status
git switch main
git switch -c feat/short-description
```

The working tree must be clean, or every existing change must belong to this task. If `main` may be behind GitHub, give the user `git pull` to run before creating the feature branch.

## 2. Commit

- Follow the `commit-message` skill: one title line, `type(scope): summary`, with no body and no attribution.
- Make small commits, each a logical step: one commit per concern (code, build/infra, docs, Claude config), so a step can be reverted alone.
- Run `venv/Scripts/python.exe -m pytest tests/unit -q` before **every** commit. There is no PR to catch a red test before `main`, so this is the safety net.
- Use the `pre-commit-reviewer` agent for significant changes.
- After each commit, tell the user the commit title and its files.

## 3. Push and open a PR

The user runs the push because it touches GitHub. Give the exact command and explain what it does:

```bash
git push -u origin feat/short-description
```

The user opens a PR targeting `main`. CI runs on the PR; wait for its checks and report their status. The Azure deploy is restricted to pushes to `main`, not PRs. Do not merge unless the user explicitly asks and required checks pass.

## Never

- commit directly to `main`
- force-push or rewrite pushed history (`reset --hard`, `rebase` of pushed commits)
- commit with red unit tests
- mix unrelated changes in one commit
