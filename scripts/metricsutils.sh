#!/bin/bash
# Connect to the live usage-metrics database as the signed-in operator, who must be the one
# who last ran metricsdeploy.sh. Sourced by metricsschema.sh and metricsrestore.sh, which
# must first load config/shared-cfg.sh and read the metricsdb deployment outputs into OUTPUTS.

CLOSED_IP=192.0.2.1   # reserved for documentation (RFC 5737), so no real machine has it

# Point the operator firewall rule at an IP address, creating the rule if need be.
set_operator_fw() {
  az postgres flexible-server firewall-rule create \
      --resource-group ${METRICS_RG} \
      --server-name ${PG_SERVER} \
      --name operator-schema-apply \
      --start-ip-address "$1" \
      --end-ip-address "$1" \
      --output none
}

# Runs on any exit. The server's deletion lock covers its firewall rules, so the rule
# cannot be deleted; pointing it at an unusable address closes it instead. A failure here
# would leave the server open to this workstation's IP, so it fails the whole script.
close_operator_fw() {
  local status=$?
  echo "Closing temporary operator firewall rule"
  if ! set_operator_fw ${CLOSED_IP}; then
    echo "ERROR: could not close firewall rule operator-schema-apply on ${PG_SERVER}." >&2
    echo "It may still admit ${MY_IP}. Re-run this script, or set the rule to ${CLOSED_IP} in the portal." >&2
    exit 1
  fi
  if [ ${status} -eq 0 ]; then
    echo "SUCCESS"
  fi
  exit ${status}
}

# Open the firewall for this workstation, and set PG_CONNECTION and PGPASSWORD for psql.
# Also sets PG_SERVER, PG_FQDN and PG_DATABASE.
# Takes over the shell's EXIT trap, which closes the rule and then, if nothing failed,
# prints SUCCESS.
open_metrics_db() {
  local admin_upn
  PG_SERVER=$(echo "${OUTPUTS}" | jq -r '.pgServerName.value')
  PG_FQDN=$(echo "${OUTPUTS}" | jq -r '.pgServerFqdn.value')
  PG_DATABASE=$(echo "${OUTPUTS}" | jq -r '.pgDatabaseName.value')

  # The default rule, AllowAllAzureIPs, does not cover this workstation's public IP.
  # The trap is set first, so that an interrupted open is still closed.
  MY_IP=$(curl -fsS https://api.ipify.org)
  trap close_operator_fw EXIT
  echo "Opening temporary firewall rule for operator IP ${MY_IP}"
  set_operator_fw ${MY_IP}

  # The Postgres access token is used as the password; the username is the operator UPN.
  admin_upn=$(az ad signed-in-user show --query userPrincipalName -o tsv)
  echo "Connecting to ${PG_FQDN}/${PG_DATABASE} as Entra admin ${admin_upn}"
  PGPASSWORD=$(az account get-access-token --resource-type oss-rdbms --query accessToken -o tsv)
  export PGPASSWORD
  PG_CONNECTION="host=${PG_FQDN} port=5432 dbname=${PG_DATABASE} user=${admin_upn} sslmode=require"
}
