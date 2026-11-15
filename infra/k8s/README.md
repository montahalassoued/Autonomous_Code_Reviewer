# Local Kubernetes

The same four services as `docker-compose.yml` (postgres, azurite, api, worker), run on the Kubernetes cluster built into Docker Desktop. It is for learning and local testing only. AKS production uses `overlays/aks`, managed PostgreSQL, and Azure Storage Queue.

| File | Kubernetes objects | Role |
|---|---|---|
| `namespace.yaml` | Namespace `code-reviewer` | Groups everything, deleted in one command |
| `cluster-config.yaml` | ConfigMap | Points the api and worker at the in-cluster postgres and azurite |
| `postgres.yaml` | Service + StatefulSet (+ its disk) | Code index and `reviews` table |
| `azurite.yaml` | Service + PVC + Deployment | Job queue (Azure Storage emulator) |
| `api.yaml` | Service (LoadBalancer :8000) + Deployment | Webhook receiver, probed on `/health` |
| `worker.yaml` | Deployment (1 replica, Recreate) | Clones the repo and runs the reviews |
| `kustomization.yaml` | - | Lists the files for `kubectl apply -k` |
| `overlays/aks/` | Production overlay | Removes local PostgreSQL/Azurite and uses managed services |

The application secrets (Groq key, GitHub token, webhook secret) are not in these files. They are created from your `.env` with `kubectl create secret`, and they stay in the cluster. The Docker Hub credentials are stored separately in `dockerhub-credentials`.

## Run it

1. Docker Desktop → Settings → Kubernetes → Enable Kubernetes. Wait for "Kubernetes running".
2. Check that `kubectl` points at it: `kubectl config use-context docker-desktop`.
3. Build and push the private Docker Hub image:
   ```bash
   docker build -t montahalassoued/code-reviewer:latest .
   docker login
   docker push montahalassoued/code-reviewer:latest
   ```
4. Create the namespace, application secret, and Docker Hub pull secret:
   ```bash
   kubectl apply -f infra/k8s/namespace.yaml
   kubectl create secret generic reviewer-secrets --from-env-file=.env -n code-reviewer
   kubectl create secret docker-registry dockerhub-credentials \
     --docker-server=https://index.docker.io/v1/ \
     --docker-username=montahalassoued \
     --docker-password=YOUR_DOCKERHUB_ACCESS_TOKEN \
     -n code-reviewer
   ```
   `.env` must set `ALLOWED_OWNERS` and the GitHub App (`GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY` on one line) or `GITHUB_TOKEN`. Values are taken literally, so write them without quotes.
5. Apply everything: `kubectl apply -k infra/k8s`
6. Watch the pods start: `kubectl get pods -n code-reviewer -w` (all `Running`, api `1/1` ready).
7. Check the api: `curl http://localhost:8000/health`

## AKS production

The GitHub Actions workflow `.github/workflows/kubernetes-cd.yml` builds and pushes the private Docker Hub image, connects to AKS, creates the runtime secrets, and applies `overlays/aks`.

Configure these repository values and secrets before enabling the workflow:

```text
Variables: AKS_RESOURCE_GROUP, AKS_CLUSTER_NAME
Secrets: AZURE_CLIENT_ID, AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID,
         DOCKERHUB_USERNAME, DOCKERHUB_TOKEN, AKS_DATABASE_URL,
         AKS_AZURE_STORAGE_CONNECTION_STRING, AKS_REVIEWER_ENV_FILE
```

`AKS_DATABASE_URL` must point to managed PostgreSQL, and `AKS_AZURE_STORAGE_CONNECTION_STRING` must point to an Azure Storage Queue account. `AKS_REVIEWER_ENV_FILE` contains the application secrets in `.env` format and must not be committed.

## Everyday commands

```bash
kubectl logs -n code-reviewer deploy/worker -f        # follow the worker's logs
kubectl describe pod -n code-reviewer -l app=api      # why a pod is not starting (events at the bottom)
docker build -t montahalassoued/code-reviewer:latest . && docker push montahalassoued/code-reviewer:latest && kubectl rollout restart -n code-reviewer deploy/api deploy/worker   # publish and run new code
kubectl delete secret reviewer-secrets -n code-reviewer   # then step 4 again, after editing .env
kubectl delete namespace code-reviewer                # remove everything, disks included
```
