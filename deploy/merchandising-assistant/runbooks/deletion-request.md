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

## What a run covers

The run reads every object under `raw/` and every version of each, whether or not the worker ever read it: blocked
and waiting files, repeats of the same content, files over the size or row limit and suppliers without a contract.
**Data received before this behaviour needs no re-indexing.** Run the request again for any deletion completed by
an earlier build: its success did not cover all of raw.

- Blocked and waiting files stay blocked and waiting. After the deletion they are replayed or discarded as usual.
- Give the identifier as the sources hold it, **with its letters** (`ACCT-7788`, not `7788`). Case and separators do
  not matter, nor does a leading `1` on a North American phone number. Names are not searched for, and a short ID is
  matched only as a whole value in a personal-data column or in a file that no contract describes.
- A value that only resembles the identifier is **not changed**: the same digits with other letters or none
  (`CUST-7788` or `7788` when the request has no prefix or had `ACCT-7788`), the identifier inside a longer value
  (`Pat (ACCT-7788)`, `X-ACCT-7788`) or a phone number joined to letters. The run fails and names the object, and a
  person decides whose it is (see below). The same ID written with another prefix (`ACC-7788`) is not recognised.
- A deletion **requested** by an earlier build for an ID with letters kept only its digits. Do not run it; make a new
  request. If such a request already ran, it may have blanked other people's records that share the digits, and
  removed their earlier versions: tell the privacy owner.
- Uploads may go on during a run. Before it succeeds, the run lists `raw/` again and reads what arrived or changed;
  it never overwrites or removes an upload it has not read. An object that keeps changing is named, so ask the
  source to pause and run again. Uploads after the final listing are not covered. A source system that still holds
  the person will send the data again, so have it removed at the source too, and repeat the request if in doubt.
- Do not replay or discard loads while a run is in progress.
- A run can take hours. Run no other **ma-operator** step for the environment until the Job ends: a sync that
  changes `deletionJob` removes it.

## If the run fails with `DELETION_INCOMPLETE`

Everything that could be rewritten has been. The log lists each remaining object with the reason. Do not close the
request. For each object, an engineer with raw access inspects it and then either removes the person by hand, or
removes the object and all its versions (only if the data may be lost), and records what was done in the ticket.
For a value that may be somebody else's, find out whose it is: if it is the person's, remove it by hand; if it
is not, leave it, record that in the ticket and close the request on that evidence, because every rerun will name it
again. A file named after the person has to be removed under that name. Then run the request again (set
`deletionJob.requestId` alone); it succeeds only when nothing is left. A malformed file is named on every run, for
every person, until it is dealt with.

A Job that stopped early (deadline `jobs.deletionDeadlineSeconds`, or out of memory) has **not** completed: run it
again. If the rerun keeps stopping, raise the deadline or the Job's memory: a partial run is never reported as
success.

### Two blocked loads for one file

A rewrite that was interrupted (the Job died or the database failed) can leave two blocked loads with the same
dataset, check and time: the original and a second hold on the rewritten content. **Discard neither.** One of them
may be the only hold on the file that is now in `raw/`, and discarding it means its records are never loaded. You do
not need to tell them apart: `discard` refuses both while the rewrite is unfinished.

Run the deletion again (the same request ID). It completes the rewrite and leaves one blocked load, with the original
load ID. Replay or discard that one as any other blocked load. If the rerun names the file under
`DELETION_INCOMPLETE`, deal with that first and run it again; the two holds stay until then.

At setup, set the request secret to `cleared`: the deletion Job cannot start while it has no value.

The application only checks that the two names differ. What enforces two people is the review rule on the values
file (CODEOWNERS and branch protection on `main`), so those must be switched on. The people who start requests
need `secretsmanager:PutSecretValue` on the request secret, which the platform owner grants.
