#!/usr/bin/env bash
# Deploy US2-only collector + full sim suite onto NvidaAITest (nvidia / US2).
# Requires: kubectl context NvidaAITest, and CORALOGIX_PRIVATE_KEY_US2 in the env
# (never commit the key).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CTX="${KUBECTL_CONTEXT:-NvidaAITest}"
NS=codeagentsim
IMAGE_TAG="${IMAGE_TAG:-demo-shape-20261214a}"
IMAGE="827602716714.dkr.ecr.us-west-2.amazonaws.com/otel-ai-agent-sim:${IMAGE_TAG}"
KUBECTL=(kubectl --context "$CTX")

SIM_DEPLOYS=(
  otel-ai-agent-sim
  otel-anthropic-admin-sim
  otel-openai-admin-sim
  otel-chatgpt-enterprise-sim
  otel-codex-compliance-sim
  otel-mcp-sim
  otel-kiro-sim
)

if [[ -z "${CORALOGIX_PRIVATE_KEY_US2:-}" ]]; then
  echo "Set CORALOGIX_PRIVATE_KEY_US2 to a US2 Send-Your-Data key." >&2
  exit 1
fi

echo "Using context ${CTX}, image ${IMAGE}"
"${KUBECTL[@]}" config use-context "$CTX" >/dev/null || true

"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/namespace.yaml"

# Secret name matches the US2-only collector Deployment (reads private_key_us2).
"${KUBECTL[@]}" -n "$NS" create secret generic coralogix-multi-export \
  --from-literal=private_key_us2="$CORALOGIX_PRIVATE_KEY_US2" \
  --dry-run=client -o yaml | "${KUBECTL[@]}" apply -f -

"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/otel-collector-configmap-us2-only.yaml"
"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/otel-collector-deployment-us2-only.yaml"

# Service for the collector (OTLP + optional — Deployment alone has no ClusterIP).
if ! "${KUBECTL[@]}" -n "$NS" get svc otel-collector-codeagentsim >/dev/null 2>&1; then
  cat <<'EOF' | "${KUBECTL[@]}" apply -f -
apiVersion: v1
kind: Service
metadata:
  name: otel-collector-codeagentsim
  namespace: codeagentsim
  labels:
    app: otel-collector-codeagentsim
spec:
  type: ClusterIP
  selector:
    app: otel-collector-codeagentsim
  ports:
    - name: otlp-grpc
      port: 24317
      targetPort: otlp-grpc
      protocol: TCP
    - name: otlp-http
      port: 24318
      targetPort: otlp-http
      protocol: TCP
EOF
fi

"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/sim-deployment.yaml"
"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/anthropic-admin-sim-deployment.yaml"
"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/openai-admin-sim-deployment.yaml"
"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/chatgpt-enterprise-sim-deployment.yaml"
"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/codex-compliance-sim-deployment.yaml"
"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/mcp-sim-deployment.yaml"
"${KUBECTL[@]}" apply -f "${ROOT}/k8s/codeagentsim/kiro-sim-deployment.yaml"

for d in "${SIM_DEPLOYS[@]}"; do
  "${KUBECTL[@]}" -n "$NS" set image "deploy/$d" "sim=${IMAGE}"
done

"${KUBECTL[@]}" -n "$NS" rollout status deploy/otel-collector-codeagentsim --timeout=180s
for d in "${SIM_DEPLOYS[@]}"; do
  "${KUBECTL[@]}" -n "$NS" rollout status "deploy/$d" --timeout=240s
done

"${KUBECTL[@]}" -n "$NS" get pods,svc
echo "Deployed to ${CTX}/${NS}."
