#!/usr/bin/env bash
set -euo pipefail

REGION="ap-southeast-2"
NAMESPACE="Luanti/GameServer"
CONTAINER="luanti"

RUNNING="$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || echo false)"
if [[ "$RUNNING" != "true" ]]; then
  exit 0
fi

STARTED_AT="$(docker inspect -f '{{.State.StartedAt}}' "$CONTAINER" 2>/dev/null || true)"
if [[ -n "$STARTED_AT" ]]; then
  LAST_LINE="$(docker logs --since "$STARTED_AT" "$CONTAINER" 2>&1 | grep 'List of players:' | tail -n 1 || true)"
else
  LAST_LINE="$(docker logs "$CONTAINER" 2>&1 | grep 'List of players:' | tail -n 1 || true)"
fi

if [[ -z "$LAST_LINE" ]]; then
  COUNT=0
else
  PLAYERS="${LAST_LINE#*List of players:}"
  COUNT="$(printf '%s' "$PLAYERS" | wc -w | tr -d ' ')"
fi

TOKEN="$(curl -sS -X PUT 'http://169.254.169.254/latest/api/token' -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')"
INSTANCE_ID="$(curl -sS -H "X-aws-ec2-metadata-token: $TOKEN" 'http://169.254.169.254/latest/meta-data/instance-id')"

aws cloudwatch put-metric-data \
  --region "$REGION" \
  --namespace "$NAMESPACE" \
  --metric-name "OnlinePlayers" \
  --unit "Count" \
  --value "$COUNT" \
  --dimensions "InstanceId=$INSTANCE_ID"
