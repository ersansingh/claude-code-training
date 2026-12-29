#!/bin/bash
# Implements: T-111
# The AWS resources the app expects, with local names.
set -euo pipefail
awslocal s3api create-bucket --bucket ma-local-raw
awslocal s3api put-bucket-versioning --bucket ma-local-raw --versioning-configuration Status=Enabled
awslocal sqs create-queue --queue-name ma-local-intake
awslocal sns create-topic --name ma-local-alerts
