# CPU-only lightweight backend image (opt-in)

The original `Dockerfile`, `docker-compose.yml`, full requirements, and
full GHCR publication pipeline remain unchanged. This is a separate
CPU runtime profile, not a claim that the full ML feature set works without
the ML packages.

## Build and launch

```sh
docker build --target runtime -f Dockerfile.cpu -t veritas-os:cpu-local .
docker compose -f docker-compose.yml -f docker-compose.cpu.yml up --build
```

Configure the existing Compose secrets, PostgreSQL URL and API key before
launch. The CPU override changes only the backend image selection, build
target and disabled model-backed embedding flag. It does not change published
ports, healthchecks, volumes, service dependencies, or the existing
authentication, encryption, storage and execution authority configuration.

## Dependencies and feature boundary

`veritas_os/requirements-cpu.txt` preserves the exact pins of the full
manifest except scikit-learn, sentence-transformers, transformers, and the
four development packages (pytest, pytest-asyncio, pytest-cov, mypy).
It adds the Redis client pin used by the existing real Redis CI tests.
PyTorch and CUDA distributions are not deliberately installed; the
actual installed dependency closure is inspected to reject unexpected
ML/GPU packages. NumPy, report tooling, LLM clients, signing/encryption,
PostgreSQL, Redis, and observability dependencies remain present.

Model-backed sentence embeddings are unavailable. The CPU image requires
`VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS=0` (or another explicit recognized
false value); an enabled or invalid flag exits before Uvicorn starts.
The entrypoint runs the unchanged application lifespan with a fixed
Uvicorn command and rejects custom CMD arguments. Container administrators
can explicitly replace an entrypoint; this is not a sandbox against them.
The existing default non-model memory path is used, not a new embedding
implementation. Switching a persisted vector index between embedding
implementations is not validated; do not reuse model-backed vector data
as if the embeddings were equivalent. Use the full image when that feature
is required.

## Evidence gate

`CPU Lightweight Image Evidence` builds the linux/amd64 runtime and a
separate test-only descendant. It checks exact checkout and image identities,
runtime size (provisional maximum 3 GiB, Docker local image size), non-root
execution, root-owned non-writable dependency directory, dependency pins,
required imports, forbidden ML/GPU/test distributions and pip consistency.
It verifies the rendered Compose override against the base configuration,
and runs existing Decide controlled-transcript, encryption startup, Bind
single-use, authentication/rate-limit and health disclosure regressions
against the derived test image. Neither test tools nor the test image are
published.

Real runtime containers are exercised on an internal Docker network with
fresh synthetic PostgreSQL and Redis instances, no host port publication,
no live provider traffic, and temporary credentials. The gate requires
successful startup and authenticated health diagnostics, refuses missing
encryption material and requested ML capabilities, checks PostgreSQL and
Redis outage refusal and recovery, runs a CPU-profile dependency audit,
and scans the same runtime image for fixable critical vulnerabilities.
Evidence includes source/image identity, size, package inventory, JUnit,
startup refusals, HTTP probe results and SHA-256 hashes of the reports.

These are proposed CI requirements until the workflow succeeds. This
does not establish production readiness, live inference, full ML parity,
end-to-end external effect, multi-architecture support, a complete
vulnerability absence guarantee, or a measured reduction against the
current full image. The historical external 20.1 GB observation is not a
same-source comparator; measure both profiles under the same conditions
before claiming a percentage reduction. The new workflow is a separate
review gate; repository branch protection is not changed.

The existing CAGE historical audit router is unchanged. New Docker,
dependency and workflow paths are intentionally outside its reviewed
product-only allowlist, so the historical audit may still be invoked.
Its missing-original failure is not a successful evidence verification.
