# OBIS validator service

The OBIS validator is a small internal Python and R microservice in
`obis-validator-service/`. It runs selected checks from the official
[`iobis/obistools`](https://github.com/iobis/obistools) project against a
complete Darwin Core Archive produced by the Annotations API.

The service is used after local validation during OBIS export generation and
by `POST /api/obis-validation/`. Clients can upload an archive to that API
endpoint; the Django API performs initial ZIP safety checks and forwards the
raw archive to the validator. The validator is not published through the
application Ingress.

## Endpoints

The internal service exposes:

* `GET /healthz` for container health checks.
* `POST /validate` for an `application/zip` Darwin Core Archive.

The Helm chart creates a ClusterIP Service for communication from the Django
pod. It does not create an Ingress, LoadBalancer, or NodePort for the validator.
The application connects through `OBIS_VALIDATOR_URL`, which defaults to the
release-local service address in Helm.

## Validation and safety limits

Before invoking R, the service rejects absolute or parent-traversing ZIP paths,
missing required archive files, oversized uploads, and archives whose expanded
size exceeds the configured limit. R execution also has a timeout.

| Setting | Default | Purpose |
| --- | ---: | --- |
| `VALIDATOR_PORT` | `8080` | Internal HTTP port |
| `VALIDATOR_MAX_UPLOAD_BYTES` | `52428800` | Maximum compressed upload size |
| `VALIDATOR_MAX_EXPANDED_BYTES` | `262144000` | Maximum total expanded size |
| `VALIDATOR_TIMEOUT_SECONDS` | `120` | Maximum R validation duration |

The Django client has corresponding `OBIS_VALIDATOR_*` settings. Keep both
sides aligned when overriding size or timeout limits. During export creation,
the API attempts these independent checks after its local checks pass. A
validator outage does not block the download; the archive's
`validation-report.json` records `independent_validation.status: unavailable`
and a warning.

## Development workflow

Docker Compose builds the validator from `docker/Dockerfile.obis-validator` and
exposes it only to the shared container network:

```bash
docker compose -f docker/docker-compose.yml up --build obis-validator api
```

Its health endpoint can be queried from the API container:

```bash
docker compose -f docker/docker-compose.yml exec api \
  curl --fail http://obis-validator:8080/healthz
```

CI publishes the dedicated image under the same GHCR package as the API, using
the `obis-latest`, `obis-v*`, and `obis-<commit-sha>` tag families.
