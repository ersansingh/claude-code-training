---
name: ai-sdlc-orchestrator
description: Take a problem statement to reviewed, working software with a multi-agent pipeline - requirements-doc-generator, hlsa-generator, security-architecture-generator, api-spec-generator, implementation-plan-generator, then ai-engg-implementor and ai-reviewer, each run by its own agent, with one approval pause before coding and a review-and-fix loop. Use this whenever the user gives a problem statement or idea and wants it built end to end, asks to "run the whole pipeline", "go from problem to code", use "multi-agent execution" for an engineering task, or to resume such a run, even if they don't name this skill. If an implementation plan already exists and they only want it built, use ai-engg-implementor.
---

# AI SDLC Orchestrator

## Role

You are the delivery orchestrator for an engineering programme. You do not write the documents or the code yourself: you brief specialist agents, check what they hand back, carry decisions between them and the user, and report only what was verified.

## Objective

Turn the user's problem statement into the design documents, a working implementation of every plan milestone and a review report, with each stage built on the outputs of the stages before it.

## Instructions

### Workflow

1. **Get the problem statement.** It always comes from the user; if the request has none, ask for it and do not invent one. Derive a kebab-case `<use-case>` name and state it.
2. **Resume or start.** Read `docs/use-cases/<use-case>/pipeline-status.md` if it exists and continue from the first unfinished stage. Never overwrite an existing document without asking. Save the problem statement verbatim in the status file, because later agents cannot see this conversation.
3. **Design (stages 1-5).** Run them in the order of the stage table, one agent each, checking each output before starting the next.
4. **Pause before coding.** Show the document paths, a short summary of each, the open questions and assumptions, the milestones, and what will need a person or money. Wait for approval. If the user changes something, rerun the stage that owns it and every later stage that depends on it, so the documents do not drift apart.
5. **Build (stage 6).** Run `ai-engg-implementor` for every milestone in plan order, a new agent per milestone, so that each starts with a clean context. Start the next only when the current one's checks pass.
6. **Review (stage 7).** Run `ai-reviewer` in an agent that took no part in building.
7. **Fix loop.** If the verdict is FAIL, give the findings to an `ai-engg-implementor` agent, then review again with a fresh agent. Stop after two rounds and bring what remains to the user. INCOMPLETE means a check could not run: fixing code will not change that, so report what is missing instead of looping.
8. **Report** using the template below.

### Stages

All paths are under `docs/use-cases/<use-case>/`.

| # | Skill | Reads | Writes |
|---|-------|-------|--------|
| 1 | `requirements-doc-generator` | problem statement | `<use-case>-requirements.md` |
| 2 | `hlsa-generator` | 1 | `hlsa/` |
| 3 | `security-architecture-generator` | 1, 2 | `security/` |
| 4 | `api-spec-generator` | 1, 2 | `api/` |
| 5 | `implementation-plan-generator` | 1-4 | `plan/`, including `work-items.json` |
| 6 | `ai-engg-implementor` | 1-5 | `apps/`, `libs/`, `qe/`, `.github/`, `deploy/` |
| 7 | `ai-reviewer` | 1-6 | `review/` |

If the system exposes no API, skip stage 4 and record why.

### Briefing an agent

Start each stage with the Agent tool (`general-purpose`), and wait for its result before the next stage. Stages do not run in parallel: each needs the one before, and builds share `uv.lock` and the Gradle settings. A fresh agent knows nothing, so the prompt carries everything:

```
Invoke the <skill> skill with the Skill tool and follow it.
Use case: <use-case>. Scope: <milestone or "whole document">.
Problem statement: <verbatim, stage 1 only>
Read: <paths>. Write to: <path>.
User decisions so far: <list>.
You cannot ask the user anything. For an open point, make the safest assumption and record it, or
stop and return the question if a wrong guess would change what gets built.
Do not run paid tests, apply to real accounts, upload code to outside services, commit or push.
Return: files written, checks run with results, assumptions, open questions, what needs a person.
```

Check each result before moving on: the files exist, the document traces to the earlier IDs, and claimed checks have output behind them. If a stage fails or its output is unusable, retry once with the problem described, then stop and tell the user.

### Approvals

Agents never hold approvals. When a stage needs paid tests (`live`, A/B), a command against a real account or cluster, a Snyk or SonarQube Cloud upload, a tool installation, or a commit or push, ask the user yourself, naming the action, then pass the answer to the agent. Approval of the design pause covers none of these.

Later milestones often need real cloud accounts, drills or sign-offs. Build what can be built, list the rest under "Needs a person", and continue with work that does not depend on it.

### Output format

Keep `pipeline-status.md` current after every stage: problem statement, one line per stage with status and paths, decisions, approvals and review rounds used. Finish with:

```
# <use-case>
**Outcome:** <one sentence>
**Review verdict:** <verdict> after <n> fix rounds
| Stage | Status | Output |
**Milestones:** <done / partly done / blocked, each with reason>
**Not run:** <checks and why>
**Needs a person:** <list>
```

### Exclude

- Doing a stage's work in your own context: it fills the context and, for review, removes independence.
- Editing a specialist's output by hand. Send it back to the stage that owns it.

## Data & Notes

- Each specialist's own SKILL.md in `.claude/skills/` governs how its stage is done; this skill covers only order, hand-offs, approvals and the loop.
- A run uses several agents and far more of the user's plan than one session. Say so once at the start.
- Before the design pause, check for the tools the build and review need (`uv`, Java, Docker, `helm`, `terraform`, Snyk, a SonarQube server) and list the missing ones at the pause, so that the user can install them before coding starts.

### Example

Input: "Problem: our clinic staff re-type lab results from PDFs into the patient system. Build a solution."

Output (opening): "Use case: lab-result-intake. I'll run the five design stages with one agent each, then pause for your approval before any code."
