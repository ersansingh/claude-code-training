# Argo CD

GitOps for every cluster: Argo CD in each environment's EKS cluster syncs from `main` of this repository.

| Path | What |
|------|------|
| `install/values.yaml`, `install/values-<env>.yaml` | Argo CD chart values: SSO, RBAC, `exec` disabled, notifications to GitHub (`repository_dispatch`) |
| `bootstrap/<env>.yaml` | Root Application (app-of-apps) for an environment |
| `clusters/<env>/` | What that cluster runs: projects, the `workloads` ApplicationSet (one app per `deploy/<app>/<env>/values.yaml`), the `addons` ApplicationSet and Argo CD itself |
| `projects/` | `workloads` (this repo only, one namespace per app) and `platform` (pinned upstream charts) |

Sync policy: dev, test and pre-prod sync automatically (prune, self-heal); **prod syncs manually** after the approved promotion PR.

## Bootstrap (once per cluster, by a platform engineer through SSO)

```bash
aws eks update-kubeconfig --name ies-<env>        # SSO role with an EKS access entry
helm install argocd argo-cd --repo https://argoproj.github.io/argo-helm --version 10.20.12 \
  -n argocd --create-namespace -f deploy/argocd/install/values.yaml -f deploy/argocd/install/values-<env>.yaml
kubectl apply -f deploy/argocd/bootstrap/<env>.yaml
```

After that, every change (including to Argo CD itself) is a reviewed PR. CI never holds cluster credentials.

## Two regions (T-139)

<!-- Implements: T-139, ADR-08 -->

**Decision (assumption G-02, not yet confirmed by privacy):** `merchandising-assistant` runs in `us-east-1` on its own
platform; the `eu-west-1` platform keeps running the invoice service only.

| | eu-west-1 (existing) | us-east-1 |
|---|---|---|
| Terraform roots | `deploy/<env>/terraform` | `deploy/<env>-us/terraform`, state `<env>-us/platform.tfstate`, prefix `ma` |
| Argo CD | `bootstrap/<env>.yaml`, `clusters/<env>/`, project `workloads` | `bootstrap/<env>-us.yaml`, `clusters/<env>-us/`, project `workloads-us` |
| GitHub environments | `<env>`, `<env>-qe`, `build` | `<env>-us`, `<env>-us-qe`, `build-us` |

An app chooses with a top-level `platform` key in **both** `<env>/values.yaml` and `<env>/infra.yaml`:

- no key: `eu-west-1`. The invoice service has none and is unaffected.
- `platform: us`: the `eu-west-1` Terraform roots and ApplicationSets skip it; only the `-us` ones take it.

Safeguards: the `eu-west-1` AppProject does not list the app's namespace, so even a wrong ApplicationSet cannot deploy
it there; `.github/scripts/tests/test_discovery.py` checks both rules. The CI workflows for the US platform do nothing
until the repository variable `US_PLATFORM_ENABLED` is `true`.

Argo CD's generator `selector` has not been tried on a cluster: check the generated Applications before the first sync.
