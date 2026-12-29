<!-- Implements: T-148, SC-35 -->
# Incident contacts and notification duties (template)

Fill in roles and team channels, not personal phone numbers or private addresses.

| Role | Team or rota | Channel | Deputy |
|------|--------------|---------|--------|
| Service owner | TODO | TODO | TODO |
| Data steward | TODO | TODO | TODO |
| Data engineering on call | TODO | TODO | TODO |
| Platform on call | TODO | TODO | TODO |
| Security | TODO | TODO | TODO |
| Privacy | TODO | TODO | TODO |
| POS source owner | TODO | TODO | TODO |
| ERP source owner | TODO | TODO | TODO |
| Supplier relationship | TODO | TODO | TODO |
| Anthropic support (account) | TODO | TODO | TODO |

| Event | Who is told | Within |
|-------|-------------|--------|
| Personal data exposed | Privacy, Security | TODO (legal decides the regulator deadline) |
| Supplier credential or file exposed | Security, Supplier relationship, the supplier | TODO |
| Model API key exposed | Security, Anthropic if misused | TODO |
| Data unavailable or wrong for merchandisers | Data steward, users | TODO |

Status message while recovering: "Figures for <dataset> are unavailable or older than usual. As-of times on each
answer show how current they are. Next update at <time>."
