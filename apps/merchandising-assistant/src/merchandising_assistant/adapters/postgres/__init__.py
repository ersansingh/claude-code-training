"""PostgreSQL adapters.

The SQL here is checked only with a fake cursor. Transactions, locks, grants and types are
proven only by the integration suite on a real PostgreSQL.

Implements: T-104, T-105, ADR-05
"""
