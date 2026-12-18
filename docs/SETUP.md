# SETUP

Step-by-step for every account.

---

## 1) GitHub Copilot / Education Pack

1. Go to https://education.github.com/pack and verify your school/work email with GitHub.
2. Activate the education benefits (including Copilot where eligible).
3. Confirm you can use Copilot in your IDE.

---

## 2) Groq (LLM)

1. Go to https://console.groq.com/ and sign up with your email.
2. Create or select an API key.
3. Copy `GROQ_API_KEY` from the Groq console.

---

## 3) Langfuse (tracing + LLM evaluation, open source)

The worker sends review traces when both project keys are set. The whole-review evaluation also supports opt-in traces and scores with `--langfuse`.

1. Run Langfuse locally with the [official Docker Compose guide](https://langfuse.com/self-hosting/deployment/docker-compose), then open `http://localhost:3000`.
2. Sign up, create an organization and a project named `autonomous-code-reviewer`, and create project API keys.
3. Set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_BASE_URL=http://localhost:3000` in the reviewer project's `.env`.
4. Run `venv/Scripts/python.exe -m eval.review_eval --only sec_sql_injection_search --langfuse` to send one case to your local instance. The evaluator creates its `review-eval-golden-prs` dataset and adds the selected case automatically.

The evaluation sends fixture prompts and model outputs to the configured Langfuse server. Self-host locally if those traces must stay on your machine; the evaluator still uses Groq for uncached calls.

---

## 4) Deploy (Azure Container Apps)

Follow [infra/README.md](../infra/README.md). It creates the Azure resources and connects the GitHub Actions deploy.

---

## 5) ngrok (Local webhook testing)

1. Go to https://ngrok.com/ and sign up.
2. Install ngrok.
3. Run: `ngrok http 8000`
4. Use the generated public URL as your GitHub webhook target.

## 6) GitHub webhook

**Recommended: a GitHub App** installed on all your repositories, which sends every push and pull request of every repo to the webhook. Follow `docs/GITHUB_APP.md`.

**Without the App** (one repo, for a quick test): in that repository, **Settings → Webhooks → Add webhook**, with `GITHUB_TOKEN` set in `.env`.

- **Payload URL:** `https://<ngrok or server URL>/webhook/github`
- **Content type:** `application/json` (a form-encoded delivery is rejected)
- **Secret:** the value of `GITHUB_WEBHOOK_SECRET` in `.env`
- **Events:** "Let me select individual events" → **Pushes** and **Pull requests**

Either way, set `ALLOWED_OWNERS=<your login>` in `.env` (or `ALLOWED_REPOS=owner/repo` for single repos): with both empty every event is ignored. Pushes are reviewed when they add or change code on a branch; pull requests when their author is a collaborator, drafts once they are marked ready.

---

## Final step: .env

Copy `.env.example` → `.env`, paste all keys, and start the stack with Docker Compose.
