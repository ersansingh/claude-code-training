# Scanners

Run from the repo root. Write output under `build/reports/ai-reviewer/`. CLI options change, so confirm with `--help` if a command is rejected. Tokens come from environment variables; never write them to a file or print them.

## Snyk

Setup: `npm install -g snyk`, then `snyk auth` (the user runs this) or set `SNYK_TOKEN`. Installing is a change to the user's machine, so ask first. Snyk Code must be enabled in the Snyk organisation.

```bash
snyk code test --json-file-output=build/reports/ai-reviewer/snyk-code.json
uv export --all-packages --no-hashes --no-emit-workspace -o build/reports/ai-reviewer/requirements.txt
snyk test --file=build/reports/ai-reviewer/requirements.txt --package-manager=pip --command=.venv/Scripts/python   # .venv/bin/python on Linux and macOS
snyk iac test deploy --json-file-output=build/reports/ai-reviewer/snyk-iac.json
snyk container test <app>:dev --file=apps/<app>/Dockerfile   # needs Docker and a built image
```

- Exit codes: 0 no issues, 1 issues found, 2 the scan failed, 3 nothing supported found. Only 0 and 1 are a completed scan.
- The requirements export is used because native `uv.lock` support is limited to some plans. The environment must be synced first (`./gradlew uvSync`).

## Sonar

Needs a SonarQube server and a token. Pick what the user has:

| Option | Code leaves the machine | Setup |
|--------|------------------------|-------|
| Existing SonarQube server | to that server | `SONAR_HOST_URL`, `SONAR_TOKEN` |
| Local server | no | `docker run -d -p 9000:9000 sonarqube:community`, create a token in the UI |
| SonarQube Cloud | yes | `SONAR_TOKEN`, organisation key |

Coverage first, then the scan (`pysonar` is Sonar's Python scanner):

```bash
uv run --no-sync pytest apps/<app>/tests/unit --cov=apps/<app>/src --cov-report=xml:build/reports/ai-reviewer/coverage.xml
uvx pysonar --sonar-host-url="$SONAR_HOST_URL" --sonar-token="$SONAR_TOKEN" --sonar-project-key=<app> \
  -Dsonar.sources=apps/<app>/src,libs -Dsonar.tests=apps/<app>/tests \
  -Dsonar.exclusions='**/tests/**' \
  -Dsonar.python.version=3.12 -Dsonar.python.coverage.reportPaths=build/reports/ai-reviewer/coverage.xml \
  -Dsonar.qualitygate.wait=true
```

A non-zero exit can mean a failed gate or a failed scan; read the log to tell which. Then fetch the results (token as the user name, empty password):

```bash
curl -s -u "$SONAR_TOKEN:" "$SONAR_HOST_URL/api/issues/search?componentKeys=<app>&resolved=false&ps=500"
curl -s -u "$SONAR_TOKEN:" "$SONAR_HOST_URL/api/hotspots/search?projectKey=<app>&ps=500"
curl -s -u "$SONAR_TOKEN:" "$SONAR_HOST_URL/api/qualitygates/project_status?projectKey=<app>"
```

For SonarQube Cloud add `-Dsonar.organization=<key>` and use `https://sonarcloud.io`.

## Fallbacks

These are narrower than Snyk and Sonar. A review that relies on them is INCOMPLETE.

| Instead of | Run |
|------------|-----|
| Snyk Code, Sonar rules | `uv run --no-sync ruff check --select S,B,C90,SIM,PL apps libs` |
| Snyk dependencies | `uvx pip-audit -r build/reports/ai-reviewer/requirements.txt` (queries a public vulnerability database) |
| Secrets | `gitleaks detect --source .` |
