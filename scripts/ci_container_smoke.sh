#!/usr/bin/env bash
# Starts the API and the worker from one image, the way production does, and
# checks both. The `docker` job in ci.yml runs it; so can anyone with Docker:
#
#   scripts/ci_container_smoke.sh wasla:ci
#
# Everything goes through scripts/entrypoint.sh, on a private network with its
# own PostgreSQL and Redis. Nothing is published to the host, and everything
# this creates is removed on exit, whether it passed or not.
set -euo pipefail

image="${1:?usage: ci_container_smoke.sh IMAGE}"
run="wasla-smoke-$$"
# Generated per run: a value written here would teach the wrong habit.
secret="$(od -An -N48 -tx1 /dev/urandom | tr -d ' \n')"

settings=(
  --network "${run}"
  -e ENVIRONMENT=test
  -e LOG_FORMAT=json
  -e JWT_SECRET="${secret}"
  -e DATABASE_URL="postgresql+asyncpg://wasla:wasla@${run}-postgres:5432/wasla"
  -e REDIS_URL="redis://${run}-redis:6379/0"
)

cleanup() {
  status=$?
  if [ "${status}" -ne 0 ]; then
    for name in api worker; do
      echo "--- ${name} logs" >&2
      docker logs --tail 80 "${run}-${name}" >&2 2>&1 || true
    done
  fi
  docker rm -f "${run}-api" "${run}-worker" "${run}-postgres" "${run}-redis" >/dev/null 2>&1 || true
  docker network rm "${run}" >/dev/null 2>&1 || true
  exit "${status}"
}
trap cleanup EXIT

fail() {
  echo "::error::$*" >&2
  exit 1
}

# wait_for WHAT CONTAINER COMMAND... - until it succeeds, for up to a minute, and
# not a second longer than the container it is about stays up.
wait_for() {
  what="$1"
  container="$2"
  shift 2
  for _ in $(seq 1 60); do
    if "$@" >/dev/null 2>&1; then
      echo "ok: ${what}"
      return 0
    fi
    [ "$(docker inspect -f '{{.State.Running}}' "${container}")" = "true" ] \
      || fail "${container} exited while waiting for: ${what}"
    sleep 1
  done
  fail "timed out waiting for: ${what}"
}

# logged NAME TEXT - whether the container's log holds it. The log is read in full first: piped to
# `grep -q`, `docker logs` is cut off at the match and fails, and pipefail reads that as absent.
logged() {
  logs="$(docker logs "${run}-$1" 2>&1)"
  grep -qF -- "$2" <<<"${logs}"
}

# stop_cleanly NAME LOG_EVENT - SIGTERM, then exit status 0 and the last thing a
# full shutdown logs. 137 is Docker killing a process that did not stop.
stop_cleanly() {
  docker stop -t 40 "${run}-$1" >/dev/null
  code="$(docker inspect -f '{{.State.ExitCode}}' "${run}-$1")"
  [ "${code}" = "0" ] || fail "the $1 exited ${code} on SIGTERM"
  logged "$1" "\"$2\"" || fail "the $1 never logged $2"
  echo "ok: the $1 stopped cleanly"
}

docker network create "${run}" >/dev/null
docker run -d --name "${run}-postgres" --network "${run}" \
  -e POSTGRES_USER=wasla -e POSTGRES_PASSWORD=wasla -e POSTGRES_DB=wasla \
  pgvector/pgvector:pg16 >/dev/null
docker run -d --name "${run}-redis" --network "${run}" redis:7-alpine >/dev/null
# Over TCP: the image's first-boot server answers on its socket alone, and is
# about to be restarted.
wait_for "PostgreSQL" "${run}-postgres" \
  docker exec "${run}-postgres" pg_isready -h 127.0.0.1 -U wasla -d wasla
wait_for "Redis" "${run}-redis" docker exec "${run}-redis" redis-cli ping

docker run -d --name "${run}-api" "${settings[@]}" -e RUN_MIGRATIONS=true "${image}" api >/dev/null
wait_for "the API is live" "${run}-api" \
  docker exec "${run}-api" curl -fsS http://127.0.0.1:8000/health/live
wait_for "the API is ready" "${run}-api" \
  docker exec "${run}-api" curl -fsS http://127.0.0.1:8000/health/ready

# Asked first with no worker running, so a pass below means a worker.
if docker run --rm "${settings[@]}" "${image}" worker-health >/dev/null 2>&1; then
  fail "worker-health passed with no worker running"
fi

docker run -d --name "${run}-worker" "${settings[@]}" "${image}" worker >/dev/null
wait_for "every worker loop is beating" "${run}-worker" \
  docker exec "${run}-worker" scripts/entrypoint.sh worker-health
logged worker '"worker.startup"' || fail "the worker never logged worker.startup"

queues="$(docker run --rm "${settings[@]}" "${image}" queues status)"
echo "${queues}"
for name in agent media ingestion; do
  grep -qE "^${name} +[0-9]+" <<<"${queues}" || fail "queues status does not list ${name}"
done

# Still up, both of them, after all of that.
for name in api worker; do
  [ "$(docker inspect -f '{{.State.Running}}' "${run}-${name}")" = "true" ] || fail "the ${name} is not running"
done

stop_cleanly worker worker.shutdown
stop_cleanly api app.shutdown
echo "the API and the worker both start, answer and stop"
