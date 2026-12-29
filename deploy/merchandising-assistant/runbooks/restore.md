<!-- Implements: T-148, T-147, NFR-06, SC-32, NFR-10 -->
# Restore the database (RPO 1 hour, RTO 4 hours)

1. Note the time of loss. Set `MA_ASSISTANT_ENABLED=false` and scale the worker to 0.
2. Restore RDS to a new instance, to the latest restorable time before the loss. Note start and finish times.
3. **Replay the deletion log:** a restore brings deleted data back. List approved requests newer than the restore
   point from `audit.deletion_request` (old instance if readable, otherwise the daily digests and the ticket
   system) and run each with `merchandising-assistant deletion run --id <id>`.
4. Point `MA_DB_HOST` at the restored instance, start the worker; it reapplies raw files newer than the restore.
5. Verify the daily provenance digests in the object-locked bucket against the restored audit records.
6. Run the drill check: `qe/nft/merchandising-assistant/tests/test_restore_drill.py` (see its docstring).
7. Re-enable the assistant.

Never exercised: there is no AWS account in use. Unproven: that replaying a deletion on a restored instance
removes every row, and that the request rows needed in step 3 survive the loss.
