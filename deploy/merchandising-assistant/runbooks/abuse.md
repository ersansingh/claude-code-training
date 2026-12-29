<!-- Implements: T-148, SC-31, SC-33 -->
# Abuse, denials, retrievals and spend

Signals: alarms `access-denials`, `retrievals`, `raw-unlisted-principal`, `model-spend-80`, `refused-requests`.

1. Identify the pseudonymous `user_subject` in the audit records. Ask the identity owner to disable the account.
2. Lower `MA_RATE_PER_MIN_USER`, `MA_DAILY_QUESTIONS_USER`, `MA_DAILY_COST_CAP_USD` or set
   `MA_ASSISTANT_ENABLED=false`.
3. Raw access by an unlisted principal is a security incident: revoke that role's session and tell Security.
4. Keep the security logs (400 days); do not delete audit records.
