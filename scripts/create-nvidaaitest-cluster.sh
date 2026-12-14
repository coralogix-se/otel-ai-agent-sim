#!/usr/bin/env bash
# Create the NvidaAITest EKS cluster (us-west-2) for a US2-only sim deploy.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CFG="${ROOT}/infra/eks/nvidaaitest-cluster.yaml"
REGION="${AWS_REGION:-us-west-2}"

aws sts get-caller-identity >/dev/null
echo "Creating cluster from ${CFG} ..."
eksctl create cluster -f "$CFG"
aws eks update-kubeconfig --region "$REGION" --name NvidaAITest --alias NvidaAITest
kubectl config use-context NvidaAITest
kubectl get nodes -o wide
echo "Done. Next: CORALOGIX_PRIVATE_KEY_US2=... bash scripts/deploy-nvidaaitest.sh"
