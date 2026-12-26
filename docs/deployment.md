# Deployment and configuration

This is a local research tool with synthetic data. It has **no authentication**. Do not expose it
to a network.

## Containers

```bash
docker compose up -d --build --wait    # workbench on 127.0.0.1:8502, API on 127.0.0.1:8002
docker compose ps                      # health of both services
docker compose logs -f api
docker compose down                    # keeps the data volume; add -v to delete it
```

- One image serves both services. It contains the application and the `api` extra only, so it calls
  no external service and offers BM25 retrieval.
- Both services share one SQLite database on the `lab-data` volume. The API starts first and creates
  it.
- Containers run as an unprivileged user with all capabilities dropped. Inside the container the
  servers listen on all interfaces; Compose publishes them on the host's loopback address only.
- The base image is pinned by digest. Update the digest deliberately.

To include the provider SDK, build with `--build-arg EXTRAS="--extra api --extra llm"` and add the
variables below to the service's `environment` in an override file that you do not commit. Model
libraries (`ml`) are not part of the image; building them in has not been tried.

The image was built and both services checked with Docker Desktop (Linux engine) on Windows. It has
not been deployed to any host.

## Environment variables

| Variable | Meaning | Default |
| --- | --- | --- |
| `DISPUTE_LAB_DB` | SQLite database shared by the workbench, API and `seed` | `.data/workspace.db` |
| `ANTHROPIC_API_KEY` | Provider credential; read by the SDK, never stored or printed here | unset |
| `DISPUTE_LAB_MODEL` | Model identifier for the LLM agent; there is no default | unset |
| `DISPUTE_LAB_ALLOW_PAID_CALLS` | Must be `1` before any paid request | unset |
| `DISPUTE_LAB_PRICE_INPUT_PER_MTOK` | USD per million input tokens, for cost estimates and caps | unset |
| `DISPUTE_LAB_PRICE_OUTPUT_PER_MTOK` | USD per million output tokens | unset |

## Health and failures

| Check | Healthy when |
| --- | --- |
| API `GET /api/health` | The database answers and the heartbeat thread is alive (`503` otherwise) |
| Workbench `GET /_stcore/health` | The Streamlit server responds; it does not check the database |

A locked or unreadable database returns `503` with `Retry-After`. Other unexpected errors return
`500` without internal detail; the traceback goes to the log. Database schema changes are applied
automatically at start-up, and a database from a newer version is refused.

## Backups

Stop the services, then copy the database together with any `-wal` file beside it.
