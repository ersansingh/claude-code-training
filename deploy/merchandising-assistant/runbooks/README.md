<!-- Implements: T-148, SC-33, SC-35 -->
# merchandising-assistant: runbooks

**Status: written, not reviewed and never rehearsed.** Nothing has been deployed. T-148 is done only when the
owners in [contacts.md](contacts.md) have reviewed each runbook, and SC-33 asks for a tabletop exercise.

| Runbook | When |
|---------|------|
| [blocked-dataset.md](blocked-dataset.md) | A load was blocked by the gate, or a dataset is stale |
| [dms-restart.md](dms-restart.md) | Change data stopped arriving or lags |
| [restore.md](restore.md) | The database is lost or corrupt |
| [revocation.md](revocation.md) | The Anthropic key or a supplier credential leaked |
| [pii-exposure.md](pii-exposure.md) | Personal data is visible outside the raw store |
| [abuse.md](abuse.md) | Unusual use, denials, retrievals or spend |
| [deletion-request.md](deletion-request.md) | A person asks for their data to be deleted |

Switches (set in `deploy/merchandising-assistant/<env>/values.yaml` under `config`, then a Git change Argo CD applies;
prod needs a manual sync):

| Key | Effect |
|-----|--------|
| `MA_ASSISTANT_ENABLED=false` | No model calls |
| `MA_DISABLED_DATASETS=sales,...` | The dataset is reported unavailable |
| `MA_PINNED_PUBLISH_IDS=sales=12` | Answers use an older publication |
| `MA_FEEDBACK_ENABLED=false` | No feedback is stored |

Rollback of a release: revert the promotion commit and sync. Database migrations only move forward.
