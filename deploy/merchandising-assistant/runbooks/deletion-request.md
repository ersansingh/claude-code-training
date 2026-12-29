<!-- Implements: T-148, NFR-10 -->
# Deletion request (two people)

1. Verify the requester's identity outside this system. The ticket holds no identifier beyond what is needed.
2. Person A puts the identifier in the request secret, from a terminal that keeps no history of it
   (`read -rs ID`, then `aws secretsmanager put-secret-value --secret-id <env>/merchandising-assistant/deletion-subject
   --secret-string "$ID"`). It never goes into Git, a workflow input or a ticket.
3. Person A runs the **ma-operator** workflow with `deletion-request`. It opens a PR that names A; a second person
   approves and merges it and syncs. The Job's log prints the request ID (`del_...`).
4. Set the request secret back to `cleared`, twice, so that no earlier secret version still holds the identifier.
5. Person B, not A, runs **ma-operator** with `deletion-approve` and the request ID. A merges it and syncs. The Job
   approves and runs the request; check its log for `objects=... rows=... versions_removed=...`.
6. Run **ma-operator** with `clear`. Record the ID and counts in the ticket. If the run failed, or after a database
   restore, set `deletionJob.requestId` alone to run it again (see [restore.md](restore.md)).

At setup, set the request secret to `cleared`: the deletion Job cannot start while it has no value.

The application only checks that the two names differ. What enforces two people is the review rule on the values
file (CODEOWNERS and branch protection on `main`), so those must be switched on. The people who start requests
need `secretsmanager:PutSecretValue` on the request secret, which the platform owner grants.
