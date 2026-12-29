<!-- Implements: T-148, SC-33 -->
# Personal data outside the raw store

Signals: alarms `redaction-blocked`, `redaction-hit`; a report from a user or the monthly sample.

1. Set `MA_ASSISTANT_ENABLED=false` (or disable the dataset). Tell Security and Privacy.
2. Find the publications (lineage) and the answers (provenance, audit page) that carried the value. Record IDs,
   never the value itself, in the incident ticket.
3. Fix the contract or detector so it cannot happen again (reviewed Git change).
4. Purge: use [deletion-request.md](deletion-request.md) for a person's identifiers; otherwise an engineer and a
   second person agree the rows to remove.
5. Privacy decides whether to notify. See [contacts.md](contacts.md).
