<!-- Implements: T-148 -->
# Blocked or stale dataset

Signals: alarms `gate-blocked`, `publication-failed`, `<dataset>-freshness`, `supplier-file-age`, `quarantined`.

1. Sign in as data steward, open **Review**, open the blocked load and read the failed check. Answers keep using
   the last good publication and show its as-of time.
2. Missing column, wrong type or bad envelope: ask the source owner for a corrected feed or agree a contract change
   (`config_files/contracts/` or `suppliers/`, a reviewed Git change).
3. Personal data in promoted text: follow [pii-exposure.md](pii-exposure.md) first.
4. When the cause is fixed, **replay** the blocked load. Later change files wait and then apply in order.
5. A supplier file is rejected whole; ask the supplier to send it again.
6. Records held as late or quarantined are decided or corrected in **Review**; the worker applies the decision.

## Discard a load that cannot be fixed

A bad file holds back every later change of its dataset. When the source cannot correct it, two people give it up:

1. The data steward runs the **ma-operator** workflow with `discard-request`, the load ID from **Review** and a
   reason without personal data. A second person approves and merges the PR and syncs.
2. A data engineer, not the steward, runs **ma-operator** with `discard-approve`. The steward merges it and syncs.
3. The next worker cycle applies the later files. The raw object is kept. Ask the source for the discarded records
   again, or run a backfill for the period, then `reconcile`.
4. Run **ma-operator** with `clear`.

Do not edit or delete raw objects by hand.
