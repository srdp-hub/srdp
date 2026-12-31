---
title: Platform Security
icon: lucide/shield-check
---

# Platform security

See [Security by deployment target](#security-by-deployment-target) for the controls on Docker Compose and Kubernetes.
See [Building SRDP](#building-srdp) for the checks applied to source code and release images.

SRDP follows three security principles.
Every container gets the least privilege it needs.
Every setting is secure by default.
Everything SRDP builds can be traced to its source.

## Building SRDP

### Development

- Pre-commit hooks run before each commit.
  They look for secrets and private keys and check code style, types and YAML.
- `just test` runs the tests that keep Docker Compose, the Helm chart and `srdp.toml` consistent.
- Contributors and AI assistants follow a review checklist for injection, least privilege, state consistency and failure order.

### Pull Request Gates

- CI runs the same hooks on all files, so skipping them locally does not get a change through.
- A change reaches `main` only through a pull request with one approval and resolved review conversations.
- A new push dismisses earlier approvals.
- Direct pushes, force pushes and deletion of `main` are blocked for everyone.

### Dependencies and Updates

Dependencies are frozen.
A build contains exactly what was reviewed.

- `uv.lock` holds a hash for every Python package file.
  A package that differs from the locked one stops the build.
- Every Python image installs exactly the versions in `uv.lock`.
  The build fails when the lock file is out of date.
- Base images, `uv` and third-party images are pinned by digest, a hash of the exact image.
- GitHub Actions and pre-commit hooks are pinned by commit SHA.
- Tests fail on a base or third-party image without a digest and on an Action or hook without a commit SHA.
- Renovate opens pull requests for new image and chart versions.
- Dependabot opens pull requests for new versions of GitHub Actions.
- A maintainer approves each version change.

### Container Images

The runtime stage of every image is a Docker Hardened Image.
An attacker finds little to use in it.

- The example project images follow the same pattern as the platform images.
- Dagster sends no usage data.

### Code and Image Scanning

- Trivy scans the images that SRDP builds on every pull request that changes them, and every day.
- Trivy scans the platform images again before a release, and a critical finding stops the release.
- A pull request fails on a critical vulnerability that has a fix.
- The daily scan reports to the GitHub Security tab and does not fail the build.
- Dependabot alerts on vulnerable Python packages.
- GitHub scans every push for secrets and blocks known credential formats.
- Each accepted risk sits in `.trivyignore` with a reason and an expiry date.

### Release Evidence

Every published platform image comes with evidence of where it came from and what it contains.
This evidence consists of build attestations, which are signed statements about an image.

- The signature shows that the image came from the SRDP build workflow and that nobody changed it afterwards.
- The build provenance records the commit, the workflow and the time of the build.
- The SBOM, a list of every package inside the image, ships with the image.
- Images are pushed by digest.
  Version tags are set last, so a tag never points at an image that failed a check.

### Verify It Yourself

- Check the signature and the build provenance as [Cloud Deployment](06-deployment.md#verifying-published-images) describes.
- Read the SBOM with `docker buildx imagetools inspect ghcr.io/srdp-hub/<image>:<version> --format '{{ json .SBOM }}'`.

## Running SRDP

### Security by deployment target

[ADR-0018](adr/0018-deployment-target-support.md) describes the proposed support policy for both targets.
Compose and Kubernetes should enforce the same application access rules.
The table distinguishes settings present in the deployment files from proposed requirements.
A manifest setting alone does not demonstrate enforcement on a running host or cluster.

| Control | Docker Compose today | Kubernetes today | Required outcome |
|:---|:---|:---|:---|
| Sign-in and TLS | Traefik and OAuth2-Proxy protect app routes, but base proxy flags skip issuer verification and TLS certificate verification for the OIDC provider. | The base chart also sets both proxy verification skips. | Verify the issuer and certificate on both targets, including with a trusted development CA. |
| First administrator | The base configuration requires the first password change of the admin, and local development waives it. | The base chart and the production example require the first password change, and `values-local.yaml` waives it. | Require the first password change on both targets. |
| Secrets and database access | Local credentials come from `.env` and setup provisions database roles. | Consumers reference named Secrets, with distinct DuckLake reader and writer credentials. | Give each workload only its own credentials and verify denied writes to both catalog and data files. |
| Container permissions | Services use capability drops and privilege restrictions. | Chart helpers and component values set security contexts, including read-only root filesystems and seccomp profiles for selected workloads. | Check effective permissions on every service and run, including writable mounts. |
| Workload identity | Host and Docker administration remain trusted capabilities. | The setup Job disables automatic ServiceAccount token mounting, and other components have their own settings. | Limit API access to the Kubernetes workloads that need it and verify their effective RBAC grants. |
| Network isolation | Published ports and Compose networks define reachable services on one host. | The PostgreSQL dependency supplies its own policies, which allow port 5432 from any source. SRDP does not yet supply a least-privilege policy for connections between its workloads. | Core ships policies for connections between SRDP workloads, as [ADR-0013](adr/0013-platform-state-and-network-needs.md) decides. The operator supplies an enforcing network plugin and the flows to external services. Verify a denied connection. |
| Admission controls | Compose has no cluster admission controller. | Pod security settings describe requested permissions, and cluster admission policy is a separate operator control. | Require compatible workload manifests and demonstrate that production admission rejects an out-of-policy pod. |

Kubernetes adds independent enforcement through workload identity, network policy and admission control.
Those protections depend on cluster configuration and do not follow from installing the chart alone.

### Least Privilege

Every part of SRDP gets only the access it needs.
SRDP applies this to what an image contains, who runs it, what it can change and which credentials it holds.

- A builder stage installs the packages, and the runtime stage has no package manager.
- The runtime stage has no shell.
- The Dagster image keeps `bash`, because the upstream Helm chart starts its pods with it.
- The example code location image keeps `tail`, which Dagster uses to capture step logs.
- Every image that SRDP builds runs as a non-root user.
- In production, Docker Compose starts one short root job.
  It gives the certificate directory to Traefik's user and then exits.
- In local development, Compose runs Traefik as your own user, so that it can read the private key of the local certificate.
- The SRDP services, Traefik, oauth2-proxy and Marquez have a read-only root filesystem, no capabilities and no privilege escalation.
- In Kubernetes, each service reads its credentials from its own Secret.
- Docker Compose reads them from `.env`.
- With S3 storage, the apps get a read-only key.
  Only Dagster and the setup service get the key that can write.

## Reporting and Standards

Report a vulnerability through [GitHub's private vulnerability reporting](https://github.com/srdp-hub/srdp/security/advisories/new).
The [security policy](https://github.com/srdp-hub/srdp/blob/main/SECURITY.md) has the details.
SRDP does not claim compliance with a standard.
The controls on this page can support the supply chain part of an assessment under NEN 7510, ISO 27001, NIS2 or the EU Cyber Resilience Act.
The [CIS Kubernetes Benchmark](cis-benchmark.md) page measures the SRDP core against Section 5 of CIS and says who can act on each finding.
