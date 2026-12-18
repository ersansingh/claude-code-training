# common-storage

Object store port with atomic local-filesystem adapter

Shared library (monorepo-conventions.md §1). Public API is what `common_storage/__init__.py` exports; changing it means updating every dependent project in the same change.

```bash
./gradlew :libs:common-storage:check
```
