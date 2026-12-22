#!/usr/bin/env bash
# Runs inside LocalStack when it is ready: the same bucket layout and secret names as AWS.
set -euo pipefail
awslocal s3api create-bucket --bucket ies-local-invoices \
  --create-bucket-configuration LocationConstraint=eu-west-1
awslocal s3api put-bucket-versioning --bucket ies-local-invoices --versioning-configuration Status=Enabled
for prefix in inbox/ results/ manifests/; do
  awslocal s3api put-object --bucket ies-local-invoices --key "$prefix"
done
awslocal secretsmanager create-secret --name local/invoice-extraction-service/anthropic-api-key \
  --secret-string "local-stub-key"
awslocal secretsmanager create-secret --name local/invoice-extraction-service/client-api-keys \
  --secret-string "local-client-key"
echo "ies-local: bucket and secrets ready"
