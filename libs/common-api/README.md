# common-api

FastAPI helpers: RFC 9457 problem responses and health endpoint

Shared library (monorepo-conventions.md §1). Public API is what `common_api/__init__.py` exports; changing it means updating every dependent project in the same change.

```bash
./gradlew :libs:common-api:check
```
