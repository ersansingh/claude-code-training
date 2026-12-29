# common-logging

JSON logging with field allow-list and redaction

Shared library (monorepo-conventions.md §1). Public API is what `common_logging/__init__.py` exports; changing it means updating every dependent project in the same change.

```bash
./gradlew :libs:common-logging:check
```

## Options for services that handle health data

Both are off by default, and existing callers see no change.

```python
configure_logging(level, allowed_fields=MY_FIELDS, library_levels=QUIET_LIBRARIES, message_text=False)
import_everything_that_runs()
if problems := logging_problems(QUIET_LIBRARIES):
    ...  # refuse to start
```

- `library_levels`: a level per logger. `QUIET_LIBRARIES` holds the HTTP clients, the Anthropic SDK and the database driver at WARNING, because they write URLs, prompts and SQL below it.
- `message_text=False`: no message, no exception text, no names of dropped fields. Put a code in the `event` field; each line also names the module and line that wrote it.
- `logging_problems`: finds a library below its level and any handler that would write free text. Run it after the imports. Start uvicorn with `log_config=None`, or its own handlers are reported.
