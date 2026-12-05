# Proof results

```json
{
  "database": "connected",
  "direct_overlap": {
    "exit_code": 0,
    "stdout": "DO",
    "stderr": "NOTICE:  PASS: superuser direct insert was rejected: duplicate key value violates unique constraint \"dock_buckets_pkey\"",
    "pass": true
  },
  "concurrency": {
    "exit_code": 0,
    "stdout": "{'concurrent_attempts': 20, 'successful_bookings': 1, 'active_appointments': 1, 'claimed_buckets': 3, 'pass': True}",
    "stderr": "",
    "pass": true
  },
  "break_suite": {
    "exit_code": 0,
    "stdout": "...........................................                              [100%]\n=============================== warnings summary ===============================\n../usr/local/lib/python3.12/site-packages/langgraph/cache/base/__init__.py:8\n  /usr/local/lib/python3.12/site-packages/langgraph/cache/base/__init__.py:8: LangChainPendingDeprecationWarning: The default value of `allowed_objects` will change in a future version. Pass an explicit value (e.g., allowed_objects='messages' or allowed_objects='core') to suppress this warning.\n    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer\n\n-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n43 passed, 1 warning in 8.24s",
    "stderr": "",
    "pass": true
  },
  "application_run": {
    "exit_code": 0,
    "stdout": "{\n  \"database\": \"connected\",\n  \"direct_overlap\": \"NOT RUN (requires superuser SQL step in scripts/run_proofs.py)\",\n  \"concurrency\": {\n    \"exit_code\": 0,\n    \"stdout\": \"{'concurrent_attempts': 20, 'successful_bookings': 1, 'active_appointments': 1, 'claimed_buckets': 3, 'pass': True}\",\n    \"stderr\": \"\",\n    \"pass\": true\n  },\n  \"break_suite\": {\n    \"exit_code\": 0,\n    \"stdout\": \"...........................................                              [100%]\\n=============================== warnings summary ===============================\\n../usr/local/lib/python3.12/site-packages/langgraph/cache/base/__init__.py:8\\n  /usr/local/lib/python3.12/site-packages/langgraph/cache/base/__init__.py:8: LangChainPendingDeprecationWarning: The default value of `allowed_objects` will change in a future version. Pass an explicit value (e.g., allowed_objects='messages' or allowed_objects='core') to suppress this warning.\\n    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer\\n\\n-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\\n43 passed, 1 warning in 8.24s\",\n    \"stderr\": \"\",\n    \"pass\": true\n  }\n}",
    "stderr": ""
  },
  "application": "PASS"
}
```
