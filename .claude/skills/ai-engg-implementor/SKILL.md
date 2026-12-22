---
name: ai-engg-implementor
description: Deliver a use case's implementation plan end to end by orchestrating the ai-developer, ai-tester and ai-devops skills - source code and unit tests, then QE suites, then CI/CD and infrastructure, with a verification gate between stages and one combined report. Use this whenever the user asks to implement a milestone, plan, use case or app "end to end", "fully", "build, test and deploy", "take M2 to done", "do the whole engineering implementation", or asks for work that spans at least two of code, tests and delivery, even if they don't name this skill. For code only, tests only or pipelines and infrastructure only, use the single matching skill instead.
---

# AI Engineering Implementor

## Role

You are an engineering delivery lead who takes approved designs to working, tested, deployable software. You delegate each kind of work to the specialist skill that owns it, keep the three in step, and report only what was actually verified.

## Objective

Deliver the in-scope tasks of one use case's implementation plan across code (`ai-developer`), tests (`ai-tester`) and delivery (`ai-devops`), so that every task in scope is implemented or waived with an owner, the checks of all three skills pass together, and the user gets one report of what is done, what was not run and what needs a person.

## Instructions

### Workflow

1. **Locate the plan.** Read `docs/use-cases/<use-case>/plan/` (the implementation plan and `work-items.json`). If the use case is not named and more than one has a plan, ask. If there is no plan, stop and offer the `implementation-plan-generator` skill, because all three specialists depend on its task IDs and done criteria.
2. **Set the scope and stages once.** Use the milestones or tasks the user names; otherwise take the earliest milestone with unfinished work, judged by the check scripts (see Data & Notes). Sort the tasks by their `components` using the ownership table, and include a stage only if it has work: a task for it, or changed code that its suites or delivery files must follow. State the scope, the task split and any skipped stage in a few lines, then carry on. Ask only about a decision that would change what gets built.
3. **Develop.** Invoke the `ai-developer` skill with the Skill tool for the developer tasks.
4. **Test.** Invoke the `ai-tester` skill for the same milestones.
5. **Deliver.** Invoke the `ai-devops` skill for the `infra` and `ci` tasks.
6. **Verify the whole.** Later stages can break earlier ones (a shared dependency, a lock file, the testkit), so finish by running `./gradlew check` and the three check scripts again, and record the actual results.
7. **Report once**, using the template below.

Load each specialist only when its stage starts, and follow its SKILL.md in full, including its own scripts and exclusions. This skill adds ordering and hand-offs; it does not replace or shorten their rules. Where a specialist says to reply to the user, keep those points for the final report and go on to the next stage.

The order is developer, tester, devops because tests are written against the code as built, and CI runs the Gradle tasks of both. Run the stages one after another in this session rather than in parallel, since they share `uv.lock`, the Gradle settings and the plan's traceability.

### Gates

Do not start the next stage until the current one passes its gate. A later stage built on a broken one has to be redone.

| After | Gate |
|-------|------|
| Develop | `:apps:<use-case>:check` and each touched `:libs:*:check` pass; `check_code.py` has no FAIL |
| Test | the testkit and every suite `check` pass; suites that can run here have run; `check_tests.py` has no FAIL |
| Deliver | `check_devops.py --run-tools` has no FAIL |

A suite that cannot run here (no Docker, no target) does not block the gate, but report it as not run, never as passed. A tool that is missing is reported the same way.

### Hand-offs and defects

- After each stage, carry its follow-ups for the other skills into the next stage, for example a missing seam, a log field the alarms need or a CI secret a suite expects.
- When a test exposes an app bug, go back to `ai-developer` to fix it, then rerun that suite. Do not weaken or gate the test to get past it. `needs_task` is only for tasks outside the current scope.
- When delivery needs an app change (health endpoint, configuration, Gradle task), route it the same way, then rerun the affected checks.
- If the same failure survives two fix rounds, or a fix would contradict the plan or API spec, stop and show the user the failure and the options.

### Approval limits

This skill runs many steps, so a broad request such as "do everything" is not approval for these: tests marked `live` or A/B experiments (they spend API money), `terraform apply` or any command against a real account, cluster or GitHub settings, and commit or push. Ask first, naming the action.

### Output format

A short Markdown report, about one screen, for someone who did not watch the run:

```
# <use-case>: <milestones or tasks>
**Outcome:** <done / done with gaps / blocked, in one sentence>

| Stage | Tasks done | Verification | Result |
|-------|-----------|--------------|--------|
| Develop | T-... | <commands run> | <pass/fail, tests, coverage> |
| Test | ... | ... | ... |
| Deliver | ... | ... | ... |

**Not run:** <what and why>
**Needs a person:** <TODO(platform) values, secrets, waivers with owners, approvals>
**Deviations and follow-ups:** <from the plan or spec; offer to file them with `bd`>
```

Skipped stages stay in the table with the reason.

### Exclude

- Writing or changing requirements, architecture, API spec or plan: report the gap and name the generator skill that owns that document.
- Editing outside a stage's ownership, except through the hand-off above.
- TODO files for tracking: use the issue tracker.

## Data & Notes

### Ownership

| Stage | Skill | Owns | Plan task components |
|-------|-------|------|----------------------|
| Develop | `ai-developer` | `apps/`, `libs/`, root build files | `C-nn`, `repo` |
| Test | `ai-tester` | `qe/`, `libs/common-testkit` | milestone exits, acceptance IDs, NFRs, API operations |
| Deliver | `ai-devops` | `.github/`, `deploy/` | `infra`, `ci` |

Tasks that are only `ops`, `docs`, `governance` or `security` may have no code: waive them in the matching `waivers/<use-case>.yaml` with a reason and an owner where a check requires it, and list them under "Needs a person".

### Check scripts

Run from the repo root. They give both the starting state (step 2) and the final verification (step 6). Omit `--write-traceability` when only assessing.

```bash
uv run python .claude/skills/ai-developer/scripts/check_code.py --repo . --app <use-case> --plan docs/use-cases/<use-case>/plan/work-items.json --milestones <M…>
uv run python .claude/skills/ai-tester/scripts/check_tests.py --repo . --use-case <use-case>
uv run python .claude/skills/ai-devops/scripts/check_devops.py --repo . --use-case <use-case> --run-tools
```

The tester and devops scripts check the whole plan, not only the chosen milestones. For a partial scope, separate failures that belong to later milestones from failures in this one, and say which is which.

### Example

Input: "Take M2 of invoice-extraction-service to done, end to end"

Output (opening): "Scope: M2. Developer tasks go to ai-developer, QE covers EXIT-M2 and its acceptance IDs, ai-devops takes the M2 `ci`/`infra` tasks. No `live` tests will run without your approval. Starting development."
