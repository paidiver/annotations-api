# Annotations API

Annotations API provides a database-backed REST API for working with image metadata, with a focus on annotations for underwater imagery.

The service is implemented using **Django** and **Django REST Framework**, with PostgreSQL/PostGIS as the backing database.

## Overview

The API stores image sets, annotation sets, images, annotations, labels, and their related metadata. It provides public read operations and authenticated write operations, together with search, import, and export workflows.

## Documentation

* [API examples](docs/API_EXAMPLES.md)
* [Deployment guide](docs/DEPLOYMENT.md)
* [OBIS validator service](docs/OBIS_VALIDATOR.md)
* [Database schema](https://paidiver.github.io/annotations-api/database/)

## Requirements

### Runtime

* Docker
* Docker Compose

### Local development (without Docker)

* Python 3.13
* uv (Python dependency management tool)

## Architecture

### Project Structure

```text
.
├── api/                # Django app (API)
├── config/             # Django project configuration
├── docker/
│   ├── docker-compose.yml
│   ├── Dockerfile
│   └── scripts/
│       └── wait-for-it.sh
├── deployment/
│   └── charts/api/       # Helm chart
├── obis-validator-service/ # Internal obistools validation service
├── manage.py
├── pyproject.toml      # Project metadata & dependencies (uv)
├── uv.lock         # Locked dependency versions
├── ruff.toml           # Ruff configuration
├── README.md
├── LICENSE
└── .env.example
```

### Dependency Management

This project uses **uv** for dependency management and environments.

Key points:

* Dependencies are defined in `pyproject.toml`
* Locked versions live in `uv.lock`
* Development tools (linting, formatting, testing) are installed via dependency groups

### Database Schema

For detailed information about the database, see the [database documentation](https://paidiver.github.io/annotations-api/database/), which is generated automatically using SchemaSpy.

### OBIS validator service

A separate internal microservice runs official `obistools` checks for Darwin
Core Archives submitted to the authenticated OBIS validation endpoint. The
Django API is its only application-facing caller; the service is not exposed
through the public Ingress. See the [OBIS validator documentation](docs/OBIS_VALIDATOR.md)
for its endpoints, safety limits, and deployment configuration.

### Deployment

The [deployment](deployment) directory contains the Helm chart used to deploy this app. For information about the deployment process, configuration options, usage instructions, and Docker images, see the [deployment guide](docs/DEPLOYMENT.md).

## Quick Start

### Docker (Recommended)

1. Create environment file

Configuration is provided via environment variables defined in `.env`.

Start from the example file:

```bash
cp .env.example .env
```

Example contents:

```bash
POSTGRES_DB=annotationsdb # Database name
POSTGRES_USER=myuser # Database user
POSTGRES_PASSWORD=mypassword # Database password
POSTGRES_HOST=db # Hostname of the PostgreSQL server (matches the service name in docker-compose)
POSTGRES_PORT=5432 # Port number for PostgreSQL

DJANGO_SECRET_KEY=dev-secret-key-change-me # Secret key for Django (change for production)
DJANGO_DEBUG=1 # Enable debug mode (set to 0 in production)
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,0.0.0.0 # Allowed hosts for Django
DJANGO_CORS_ALLOWED_ORIGINS=http://localhost:3000,https://paidiver.github.io # Allowed CORS origins
DJANGO_CORS_ALLOW_ALL=1 # Allow all CORS origins (set to 0 in production)
WORMS_API_BASE_URL=https://marinespecies.org/rest # Base URL for the WoRMS API
CACHED_WORMS_API_BASE_URL=https://worms-cache.paidiver.site/api # Base URL for the cached WoRMS API (can point to local instance if needed)
CACHED_WORMS_API_TOKEN=mysecrettoken # Token for authenticating with the cached WoRMS API
OBIS_VALIDATOR_URL=http://obis-validator:8080 # Internal OBIS validator service URL
OBIS_VALIDATOR_TIMEOUT_SECONDS=120 # Timeout for OBIS validator service requests
OBIS_VALIDATOR_MAX_UPLOAD_BYTES=52428800 # Maximum size of uploaded archives (50 MiB)
OBIS_VALIDATOR_MAX_EXPANDED_BYTES=262144000 # Maximum size of uncompressed archives (250 MiB)
```

2. Build and run the stack

First, ensure you have a shared Docker network named `shared_services` (used for inter-container communication with the WoRMS cache API if necessary):

```bash
docker network create shared_services
```

Then run the stack:

```bash
docker compose -f docker/docker-compose.yml up --build
```

This will:

* Start PostgreSQL/PostGIS
* Run Django migrations
* Start the Django development server
* Start the internal OBIS validator service

3. Test the API

Health endpoint:

```
http://localhost:8000/api/health/
```

Expected response:

```json
{"status": "ok"}
```

API schema and documentation:

```
http://localhost:8000/api/docs/
```

4. Worms cache API

If you set the environment variable `CACHED_WORMS_API_BASE_URL` to point to a local instance of the WoRMS cache API, you may need to start that separately. Please follow the instructions in the [worms-cache repo](https://github.com/paidiver/worms-cache).


### Running Locally Without Docker

1. Install dependencies

```bash
uv sync --locked
```

2. Start only the database via Docker

```bash
docker compose -f docker/docker-compose.yml up -d db
```

3. Apply migrations

```bash
uv run --locked python manage.py migrate
```

4. Run the development server

```bash
uv run --locked python manage.py runserver
```

### Database Migrations

Create new migrations after modifying models:

```bash
docker compose -f docker/docker-compose.yml exec api python manage.py makemigrations
```

To add some descriptive name to migration file that is going to generate, use `--name` flag while running migration command. And once the migration file is created, make sure to add some descriptive docstring on top of the file as well.

```bash
docker compose -f docker/docker-compose.yml exec api python manage.py makemigrations --name migration_description
```

Apply migrations:

```bash
docker compose -f docker/docker-compose.yml exec api python manage.py migrate
```

### API Token Generation

This project is configured to use [TokenAuthentication](https://www.django-rest-framework.org/api-guide/authentication/#tokenauthentication)
for any requests that modify data. Anonymous users may only use "safe" methods (`GET`, `HEAD` or `OPTIONS`).
The project includes a management command to create a new user with an auth token:

```bash
uv run --locked python manage.py create_user_with_token <username> <password>
```

The created API token is returned in the command output. Please ensure to store this token safely.

Example output:
```
User created: myUser. API token (please store this securely): 1fa4a1e49e43bad0b96bf26e8bbcde0379892374
```

Remove shell history to keep sensitive data like passwords safe.

### Sample Data Generation

For development and testing, the project includes a management command that seeds the database with realistic fake data:

```bash
docker compose -f docker/docker-compose.yml run --rm api \
  python manage.py seed_demo_data
```

To customise the amount of data:

```bash
uv run --locked python manage.py seed_demo_data \
  --image-annotation-sets 3 \
  --images-per-image-set 15 \
  --labels-per-annotation-set 25 \
  --creators 12 \
  --annotations-per-image 3 \
  --annotation-labels 150
```

⚠️ IMPORTANT: Development use only. Do not run against production databases.

## Development Workflow

### Formatting

Format code using Ruff through `uv`:

```bash
uv sync --locked --only-group lint
uv run --locked --only-group lint ruff format .

# Compose builds the development image with Ruff and pytest installed.
docker compose -f docker/docker-compose.yml run --build --rm api ruff format .
```

### Linting

Run lint checks:

```bash
uv run --locked --only-group lint ruff check .
uv run --locked --only-group lint ruff format --check .

# Compose builds the development image with Ruff and pytest installed.
docker compose -f docker/docker-compose.yml run --build --rm api ruff check .
docker compose -f docker/docker-compose.yml run --build --rm api ruff format --check .
```

### Tests

Run the Django test suite with pytest:

```bash
docker compose -f docker/docker-compose.yml run --build --rm api pytest -ra -v
```

The Compose command starts the PostGIS database dependency. For a local Python
environment, start the database first, then run:

```bash
uv sync --locked --no-default-groups --group test
uv run --locked --no-default-groups --group test pytest -ra -v
```

## API Examples

A collection of example API requests and responses is available in the [API Examples](docs/API_EXAMPLES.md) document.

## Acknowledgements

This project was supported by the UK Natural Environment Research Council (NERC) through the *Tools for automating image analysis for biodiversity monitoring (AIAB)* Funding Opportunity, reference code **UKRI052**.
