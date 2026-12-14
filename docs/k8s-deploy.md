# Deploying the AI agent sims to Kubernetes (today)

This is the **production-style demo path we use day-to-day**: EKS cluster **`coralogixDemo`**, namespace **`codeagentsim`**, images in ECR, telemetry via in-cluster collector → Coralogix.

If you only need local/kind experiments, see the main `README.md` and `scripts/kind-deploy-*.sh` instead.

---

## What you need

| Requirement | Details |
|-------------|---------|
| AWS account | **`827602716714`** (Coralogix SE / demo account) |
| Region | **`us-west-2`** |
| EKS cluster | **`coralogixDemo`** (Kubernetes **1.36**, ACTIVE) |
| Cluster ARN | `arn:aws:eks:us-west-2:827602716714:cluster/coralogixDemo` |
| API endpoint | `https://EEF9B361EDE7A3F0C0227D6AC7BA923C.gr7.us-west-2.eks.amazonaws.com` |
| Namespace | **`codeagentsim`** |
| ECR repo | `827602716714.dkr.ecr.us-west-2.amazonaws.com/otel-ai-agent-sim` |
| Tools | `aws` CLI (SSO), `kubectl`, Docker Desktop / `docker buildx` |
| Repo access | Clone of `coralogix-se/otel-ai-agent-sim` |

**Access reality:** you need IAM permission on account `827602716714` that can (1) call EKS (`eks:DescribeCluster` + `kubectl` via the cluster’s aws-auth / access entries), (2) push/pull ECR, and (3) usually SSO into a role such as `AWSReservedSSO_FullAdminAccess_*`. If you do not have that account, ask a SE with access to add you (SSO assignment + EKS access entry / `aws-auth`). Without AWS access you cannot deploy yourself; someone else must build/push and apply.

---

## One-time: AWS SSO + kubeconfig

We do **not** check in a static kubeconfig. EKS auth uses short-lived tokens from your AWS identity. Generate kubeconfig locally:

```bash
# Log into the org SSO (browser / device code)
aws sso login

# Confirm you are in the right account
aws sts get-caller-identity
# Expect Account: "827602716714"

# Write/update kubeconfig for the demo cluster
aws eks update-kubeconfig \
  --region us-west-2 \
  --name coralogixDemo \
  --alias coralogixDemo

kubectl config use-context coralogixDemo
kubectl -n codeagentsim get deploy
```

Useful checks:

```bash
kubectl config current-context
# → coralogixDemo   (or the full EKS ARN context)

kubectl -n codeagentsim get pods
```

If `get-caller-identity` fails with SSO expired, run `aws sso login` again. If `kubectl` fails with auth errors after a successful STS call, you are likely missing EKS RBAC / access entry for your role—not a kubeconfig formatting issue.

---

## What already runs in `codeagentsim`

Typical Deployments (all share the same image unless noted):

| Deployment | Role |
|------------|------|
| `otel-collector-codeagentsim` | OTLP receive + Prometheus scrape → Coralogix fan-out |
| `otel-ai-agent-sim` | Claude / Cursor / Copilot / Gemini / Codex CLI mix (`app.py`) |
| `otel-anthropic-admin-sim` | Anthropic Admin + Claude Products |
| `otel-openai-admin-sim` | OpenAI Administration / API Platform |
| `otel-chatgpt-enterprise-sim` | ChatGPT Enterprise adoption + compliance |
| `otel-codex-compliance-sim` | Codex compliance posture |
| `otel-mcp-sim` | MCP server spans |
| `otel-kiro-sim` | Kiro daily metrics + AWS bill gauges |

Collector credentials live in Secret **`coralogix-multi-export`** (keys such as `private_key_us2`, `private_key_eu1`, `private_key_onlineboutique_dev`). Templates: `k8s/codeagentsim/secret-multi-export.example.yaml`, `k8s/codeagentsim/secrets.env.example`. **Do not commit real keys.**

Sims talk to the collector at `otel-collector-codeagentsim:24317` (insecure in-cluster gRPC). They do **not** hold Coralogix API keys.

---

## Day-to-day redeploy (what we do now)

### 1. Pick an image tag

Use a dated tag, e.g. `demo-shape-20261202a`. Update the `image:` line in the Deployment YAMLs under `k8s/codeagentsim/` you care about (or `kubectl set image` after push).

Registry:

```text
827602716714.dkr.ecr.us-west-2.amazonaws.com/otel-ai-agent-sim:<tag>
```

### 2. Build and push (linux/amd64)

```bash
cd /path/to/otel-ai-agent-sim

ECR=827602716714.dkr.ecr.us-west-2.amazonaws.com
TAG=demo-shape-YYYYMMDDx          # e.g. demo-shape-20261202a
IMAGE=$ECR/otel-ai-agent-sim:$TAG

aws ecr get-login-password --region us-west-2 \
  | docker login --username AWS --password-stdin "$ECR"

docker buildx build --platform linux/amd64 -t "$IMAGE" --push .
```

### 3. Apply manifests and roll pods

From repo root, with context `coralogixDemo`:

```bash
CTX=coralogixDemo
NS=codeagentsim
IMAGE=827602716714.dkr.ecr.us-west-2.amazonaws.com/otel-ai-agent-sim:demo-shape-YYYYMMDDx

# Collector scrape config (needed when adding jobs, e.g. Kiro)
kubectl --context "$CTX" apply -f k8s/codeagentsim/otel-collector-configmap.yaml
kubectl --context "$CTX" -n "$NS" rollout restart deploy/otel-collector-codeagentsim

# Sims (apply whichever you changed)
kubectl --context "$CTX" apply -f k8s/codeagentsim/sim-deployment.yaml
kubectl --context "$CTX" apply -f k8s/codeagentsim/anthropic-admin-sim-deployment.yaml
kubectl --context "$CTX" apply -f k8s/codeagentsim/openai-admin-sim-deployment.yaml
kubectl --context "$CTX" apply -f k8s/codeagentsim/chatgpt-enterprise-sim-deployment.yaml
kubectl --context "$CTX" apply -f k8s/codeagentsim/codex-compliance-sim-deployment.yaml
kubectl --context "$CTX" apply -f k8s/codeagentsim/mcp-sim-deployment.yaml
kubectl --context "$CTX" apply -f k8s/codeagentsim/kiro-sim-deployment.yaml

# Point every sim container at the new tag (container name is "sim")
for d in otel-ai-agent-sim otel-anthropic-admin-sim otel-openai-admin-sim \
         otel-chatgpt-enterprise-sim otel-codex-compliance-sim otel-mcp-sim otel-kiro-sim; do
  kubectl --context "$CTX" -n "$NS" set image "deploy/$d" "sim=$IMAGE"
  kubectl --context "$CTX" -n "$NS" rollout status "deploy/$d" --timeout=180s
done

kubectl --context "$CTX" -n "$NS" get pods,deploy
```

Single-deployment helper (builds + restarts **one** Deployment, default `otel-ai-agent-sim`):

```bash
IMAGE_TAG=demo-shape-YYYYMMDDx \
KUBECTL_CONTEXT=coralogixDemo \
K8S_NAMESPACE=codeagentsim \
K8S_DEPLOYMENT=otel-ai-agent-sim \
bash scripts/redeploy.sh
```

### 4. Sanity checks

```bash
kubectl --context coralogixDemo -n codeagentsim get pods
kubectl --context coralogixDemo -n codeagentsim logs deploy/otel-ai-agent-sim --tail=30
kubectl --context coralogixDemo -n codeagentsim logs deploy/otel-kiro-sim --tail=20
```

Pods should be `1/1 Running` with **0** restarts shortly after rollout. Optional: `docs/post-deploy-validation.md` and `scripts/run-dashboard-regression.sh` (needs `cx` CLI + Coralogix profile).

---

## First-time / empty namespace (rare)

Only if `codeagentsim` is missing or the collector Secret was deleted:

1. `kubectl apply -f k8s/codeagentsim/namespace.yaml`
2. Create Secret `coralogix-multi-export` from the example / SE-held keys
3. Apply collector ConfigMap + Deployment
4. Apply sim Deployments as above
5. Confirm nodes can pull from ECR (cluster nodes use the account’s pull path; your laptop needs push rights)

---

## Related paths (not the daily EKS path)

- **`k8s/deployment.yaml`** — older `ai-agent-sim` namespace, direct OTLP to Coralogix (single key)
- **`otel-ai-agent-sim` EKS cluster** (`*.eksctl.io` context) — separate cluster; often drained / not the active demo target
- **kind** — `scripts/kind-deploy-*.sh` for local compliance / OpenAI experiments
- **`NvidaAITest`** — dedicated EKS cluster (US2-only collector → nvidia). Same sim suite as `coralogixDemo` (Claude mix, Anthropic/OpenAI admin, ChatGPT Enterprise, Codex compliance, MCP, Kiro). Config: `infra/eks/nvidaaitest-cluster.yaml`. Create: `bash scripts/create-nvidaaitest-cluster.sh`. Deploy: `CORALOGIX_PRIVATE_KEY_US2=… bash scripts/deploy-nvidaaitest.sh`. Tags: **`exclude_scale_down=true`**; nodegroup **`minSize=1`** (prefer **`desiredSize=2`** when running the full suite).

---

## Quick reference card

```text
AWS account:     827602716714
Region:          us-west-2
Cluster:         coralogixDemo   (primary multi-tenant demo)
                 NvidaAITest     (small US2-only)
kubectl alias:   coralogixDemo / NvidaAITest
                 (aws eks update-kubeconfig --alias …)
Namespace:       codeagentsim
ECR image:       827602716714.dkr.ecr.us-west-2.amazonaws.com/otel-ai-agent-sim:<tag>
Collector:       otel-collector-codeagentsim:24317
Scale-down tag:  exclude_scale_down=true
```
