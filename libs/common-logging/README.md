# common-logging

JSON logging with field allow-list and redaction

Shared library (monorepo-conventions.md §1). Public API is what `common_logging/__init__.py` exports; changing it means updating every dependent project in the same change.

```bash
./gradlew :libs:common-logging:check
```
