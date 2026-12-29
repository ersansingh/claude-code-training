# common-api

FastAPI helpers: RFC 9457 problem responses and health endpoint

Shared library (monorepo-conventions.md §1). Public API is what `common_api/__init__.py` exports; changing it means updating every dependent project in the same change.

```bash
./gradlew :libs:common-api:check
```

## Options for APIs whose input is sensitive

All are off by default, and existing callers see no change.

```python
install_problem_handlers(app, request_ids=True, no_store=True, fixed_validation_text=True)
```

- `request_ids`: every reply has `X-Request-ID`, made by the service, and every problem has `request_id`. `request_id_of(request)` gives it to a handler.
- `no_store`: every reply has `Cache-Control: no-store`, the 500 included.
- `fixed_validation_text`: a 422 has fixed text and names only fields of the API's contract. For an unknown field it names the parent.

Call it after any other `add_middleware`, so that replies of other middleware get the headers too.
