#!/bin/bash
# Restore a copy of the usage-metrics database, normally to a temporary PostgreSQL server on
# this machine.
#
# Usage:
#   bash scripts/metricsrestore.sh start          start the temporary server
#   bash scripts/metricsrestore.sh list           list the copies
#   bash scripts/metricsrestore.sh copy <name>    load a copy into the temporary server
#   bash scripts/metricsrestore.sh stop           remove the temporary server and its data
#
#   bash scripts/metricsrestore.sh copy <name> --live
#       load a copy into the live server instead, after that has been lost and recreated
#
# Loading creates the tables if they are missing, and checks the row counts against the
# copy's manifest. It refuses to load into a table that already holds data. Everything
# happens in one transaction, so a failure leaves the target as it was.
#
# Requires: Docker and openssl (except for list and --live), az CLI (logged in as the operator
# who last ran metricsdeploy.sh, which grants read access to the copies), the psql client, jq
# and curl.
set -euo pipefail

CONTAINER_NAME=metrics-restore
LOCAL_PORT=5433     # not 5432, in case this machine already runs PostgreSQL

usage() {
  echo "Usage: bash scripts/metricsrestore.sh start | list | copy <name> [--live] | stop" >&2
  exit 1
}

# Sets LOCAL_CONNECTION. The password is random, and is held only by the container.
find_local_server() {
  local password
  if ! password=$(docker exec "${CONTAINER_NAME}" printenv POSTGRES_PASSWORD); then
    echo "ERROR: the temporary server is not running. Start it with: bash scripts/metricsrestore.sh start" >&2
    exit 1
  fi
  LOCAL_CONNECTION="postgresql://postgres:${password}@localhost:${LOCAL_PORT}/postgres"
}

start_local_server() {
  local tries=0
  if [ -n "$(docker ps --quiet --filter "name=^${CONTAINER_NAME}$")" ]; then
    echo "The temporary server is already running"
  else
    echo "Starting the temporary server"
    docker run --rm --detach --name "${CONTAINER_NAME}" -e POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
        -p "127.0.0.1:${LOCAL_PORT}:5432" postgres:16 > /dev/null
  fi
  # Ask over TCP: while the image sets itself up, it runs a server that only has a socket.
  until docker exec "${CONTAINER_NAME}" pg_isready --quiet --host 127.0.0.1; do
    tries=$((tries + 1))
    if [ "${tries}" -ge 60 ]; then
      echo "ERROR: the temporary server did not become ready. See: docker logs ${CONTAINER_NAME}" >&2
      exit 1
    fi
    sleep 1
  done
  find_local_server
  echo "To connect to it:"
  echo "  psql \"${LOCAL_CONNECTION}\""
}

COMMAND="${1:-}"
COPY=""
LIVE=false
case "${COMMAND}" in
  start)
    [ "$#" -eq 1 ] || usage
    start_local_server
    echo "SUCCESS"
    exit 0 ;;
  stop)
    [ "$#" -eq 1 ] || usage
    docker stop "${CONTAINER_NAME}" > /dev/null
    echo "SUCCESS"
    exit 0 ;;
  list)
    [ "$#" -eq 1 ] || usage ;;
  copy)
    [ "$#" -eq 2 ] || [ "$#" -eq 3 ] || usage
    COPY="$2"
    if [ "$#" -eq 3 ]; then
      [ "$3" = --live ] || usage
      LIVE=true
    fi ;;
  *) usage ;;
esac

# Check for the target before spending time on the download.
if [ "${COMMAND}" = copy ] && [ "${LIVE}" = false ]; then
  find_local_server
fi

# Run from the parent of the scripts directory.
cd "$(dirname "$0")/.."

# Configuration: subscription, RG.
. config/shared-cfg.sh

az account set --subscription "${SUBSCRIPTION}"

# Where the copies are, from the metricsdb deployment outputs.
OUTPUTS=$(az deployment group show -g "${METRICS_RG}" -n metricsdb --query properties.outputs -o json)
ACCOUNT=$(echo "${OUTPUTS}" | jq -r '.backupStorageName.value')
CONTAINER=$(echo "${OUTPUTS}" | jq -r '.backupContainerName.value')

if [ "${COMMAND}" = list ]; then
  # A copy is complete only if it has a manifest.
  az storage blob list --account-name "${ACCOUNT}" --container-name "${CONTAINER}" \
      --auth-mode login --num-results '*' --query "[].name" -o tsv \
    | sed -n 's#/manifest\.json$##p'
  exit 0
fi

WORKDIR=$(mktemp -d)
trap 'rm -rf "${WORKDIR}"' EXIT

echo "Downloading copy ${COPY}"
az storage blob download-batch --account-name "${ACCOUNT}" --source "${CONTAINER}" \
    --auth-mode login --pattern "${COPY}/*" --destination "${WORKDIR}" --output none

MANIFEST="${WORKDIR}/${COPY}/manifest.json"
if [ ! -f "${MANIFEST}" ]; then
  echo "ERROR: no complete copy called ${COPY}" >&2
  exit 1
fi

# The copy's table names, column names and counts go into SQL and a shell command below, so
# refuse anything unexpected.
check_format() {
  if ! [[ "$2" =~ $3 ]]; then
    echo "ERROR: the copy has an unexpected $1: $2" >&2
    exit 1
  fi
}
NAME='[a-z_][a-z0-9_]*'

# Build one SQL script, so that it all runs in one transaction. The column names come from
# each file's header, so a copy taken before a column was added can still be loaded.
SCRIPT="${WORKDIR}/restore.sql"
{
  echo 'BEGIN;'
  cat scripts/metricsschema.sql
  jq -r '.tables | to_entries[] | "\(.key) \(.value)"' "${MANIFEST}" | while read -r table rows; do
    check_format "table name" "${table}" "^${NAME}\$"
    check_format "row count" "${rows}" '^[0-9]+$'
    file="${WORKDIR}/${COPY}/${table}.csv.gz"
    gunzip -t "${file}"
    IFS= read -r columns < <(gunzip -c "${file}")
    check_format "header in ${table}" "${columns}" "^${NAME}(,${NAME})*\$"
    cat <<EOSQL
\\echo Loading ${table}: ${rows} rows
DO \$\$ BEGIN
  IF EXISTS (SELECT 1 FROM ${table}) THEN
    RAISE EXCEPTION 'table ${table} already holds data';
  END IF;
END \$\$;
\\copy ${table} (${columns}) FROM PROGRAM 'gunzip -c "${file}"' WITH (FORMAT csv, HEADER MATCH)
DO \$\$ BEGIN
  IF (SELECT count(*) FROM ${table}) <> ${rows} THEN
    RAISE EXCEPTION 'table ${table} does not have the ${rows} rows in the manifest';
  END IF;
END \$\$;
EOSQL
  done
  echo 'COMMIT;'
} > "${SCRIPT}"

load_into() {
  psql "$1" -v ON_ERROR_STOP=1 --quiet --no-psqlrc -f "${SCRIPT}"
}

if [ "${LIVE}" = true ]; then
  # open_metrics_db takes over the EXIT trap, so call it in a subshell. The subshell's trap
  # closes the firewall rule and prints SUCCESS; this shell's trap still removes WORKDIR.
  (
    . scripts/metricsutils.sh
    open_metrics_db
    load_into "${PG_CONNECTION}"
  )
else
  load_into "${LOCAL_CONNECTION}"
  echo "To look at the data:"
  echo "  psql \"${LOCAL_CONNECTION}\""
  echo "SUCCESS"
fi
