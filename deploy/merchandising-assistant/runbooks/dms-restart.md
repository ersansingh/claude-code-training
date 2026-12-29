<!-- Implements: T-148, T-142 -->
# DMS replication stopped or lagging

Signals: alarms `dms-latency`, `<dataset>-freshness` (one per POS or ERP dataset).

A freshness alarm alone does not prove a fault: the watermark is the newest change received, so a table
with no changes (master data, stores closed) looks the same as a stalled feed. `dms-latency` and the
task state tell them apart.

1. Check the replication task's state, `CDCLatencySource` and task log in AWS DMS.
2. Check source connectivity and that the source still keeps the log position (MySQL binlog, SQL Server or
   PostgreSQL retention). Involve the source owner.
3. **Resume** the task. Do not restart with "reload target" unless the source owner and data engineering agree.
4. If the log position is gone: take a history extract from the source and run
   `merchandising-assistant backfill --dataset <sales|returns|order_line> --id <extract> --requested-by <you>`,
   or request it in **Operations**. Reload master data with a full load of those tables.
5. Run `merchandising-assistant reconcile --dataset <dataset> --end-date <date>` and confirm it prints `matched`.

Before enabling DMS in an AWS account, check whether it has the role `dms-vpc-role`
(`aws iam get-role --role-name dms-vpc-role`). If it has none, set `dms.create_vpc_role: true` in the
`infra.yaml` of **one** environment of that account. Do not set it where the role exists: the apply fails.

DMS is created disabled (`dms.enabled: false`) until the source DBAs have proved it per engine (task T-150).
