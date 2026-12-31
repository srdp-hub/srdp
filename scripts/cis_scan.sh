#!/usr/bin/env bash
# Run the pinned scanner with temporary, read-only access to the local kind stack.
set -euo pipefail

namespace=${1:?missing namespace}
shift
kube=(kubectl --context kind-srdp --namespace "$namespace")
# Keep only the API endpoint and CA. Never pass the administrator's user to Docker.
cluster=$(kind get kubeconfig --internal --name srdp |
  kubectl config view --kubeconfig=/dev/stdin --raw -o jsonpath='{.clusters[0].cluster}' |
  jq -ec '{server: .server, "certificate-authority-data": ."certificate-authority-data"} |
    select(.server and ."certificate-authority-data")')
context_ca=$("${kube[@]}" config view --minify --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')
if [[ -z "$context_ca" || "$context_ca" != "$(jq -r '."certificate-authority-data"' <<< "$cluster")" ]]; then
  echo "The kind-srdp context does not match the local srdp cluster." >&2
  exit 1
fi

account=$("${kube[@]}" create -f - -o jsonpath='{.metadata.name}' <<'YAML'
apiVersion: v1
kind: ServiceAccount
metadata:
  generateName: srdp-cis-
automountServiceAccountToken: false
YAML
)
created=("serviceaccount/$account")
cleanup_scanner() {
  "${kube[@]}" delete --ignore-not-found --wait=false "${created[@]}" >&2
}
trap cleanup_scanner EXIT

# Register only objects this invocation successfully created.
create_grant() {
  "${kube[@]}" create "$1" "$account" "${@:2}" >&2
  created+=("$1/$account")
}
create_grant role --verb=list \
  --resource=pods,serviceaccounts,replicationcontrollers,services,endpoints,persistentvolumeclaims,configmaps \
  --resource=podtemplates,horizontalpodautoscalers.autoscaling,leases.coordination.k8s.io,csistoragecapacities.storage.k8s.io \
  --resource=deployments.apps,statefulsets.apps,replicasets.apps,daemonsets.apps,jobs.batch,cronjobs.batch \
  --resource=roles.rbac.authorization.k8s.io,rolebindings.rbac.authorization.k8s.io \
  --resource=ingresses.networking.k8s.io,networkpolicies.networking.k8s.io,poddisruptionbudgets.policy,endpointslices.discovery.k8s.io
create_grant rolebinding --role="$account" --serviceaccount="$namespace:$account"
create_grant clusterrole --verb=list \
  --resource=mutatingwebhookconfigurations.admissionregistration.k8s.io,validatingwebhookconfigurations.admissionregistration.k8s.io \
  --resource=namespaces,clusterroles.rbac.authorization.k8s.io,clusterrolebindings.rbac.authorization.k8s.io
create_grant clusterrolebinding --clusterrole="$account" --serviceaccount="$namespace:$account"

"${kube[@]}" create token "$account" --duration=10m |
  jq -eRn --argjson cluster "$cluster" '
    input | select(length > 0) | {
      apiVersion: "v1", kind: "Config",
      clusters: [{name: "kind-srdp", cluster: $cluster}],
      users: [{name: "scanner", user: {token: .}}],
      contexts: [{name: "scan", context: {cluster: "kind-srdp", user: "scanner"}}],
      "current-context": "scan"
    }' | "$@"
