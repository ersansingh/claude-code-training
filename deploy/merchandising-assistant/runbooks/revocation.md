<!-- Implements: T-148, SC-33 -->
# Key and supplier credential revocation

## Anthropic API key
1. Revoke the key in the Anthropic console (workspace of this environment).
2. Set `MA_ASSISTANT_ENABLED=false` if a new key is not ready.
3. Put the new key in Secrets Manager (`anthropic-api-key` of this app and environment), then restart the web
   Deployment with a Git change (bump `podAnnotations.secretRevision`).
4. Review usage in the console and the `month_to_date_cost_usd` metric for misuse.

## Supplier credential
1. Disable the supplier's SFTP user (Terraform `suppliers` entry, or the console first in an emergency).
2. Do not publish files received since the suspected leak: add the supplier's dataset to `MA_DISABLED_DATASETS`,
   keep the raw objects as evidence.
3. Check CloudTrail data events of the raw bucket for that user.
4. Issue a new public key only after the supplier confirms the cause.

## Session signing keys
Add the new key first in `session-keys` (the first signs, all verify), restart, then remove the old one after the
session lifetime. Removing the old key at once signs everyone out.
