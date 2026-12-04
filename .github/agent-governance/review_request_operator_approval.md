# Review Request Operator Approval

Status: active governance rule.
Tracking issue: #460.

## Permanent operator retirement: DCOIR Review (2026-12-03)

DCOIR Review / OpenRouter PR review is **permanently retired from the review process** for `malwaredevil/dcoir-collector`. All agent runtimes, branches, PRs, aliases (including `/dcoir-review`, `/or-review` and `/openrouter-review`), modes, reruns and equivalent automation are in scope, regardless of cost. Do not run, trigger, post, schedule, confirm, propose, recommend or ask permission for the retired service. It is not an applicable review or readiness gate, not a discretionary waiver.

Generic proceed/review/Ready/merge approvals and even prior or new per-invocation approvals do not reactivate it. Reintroduction requires a new, separately authorized governance change; do not solicit one. Do not automatically substitute another paid review.

Preserve applicable Prog/Adva internal adversarial review, operator-controlled independent review (including Copilot and Codex), exact-head evidence, all required GitHub Actions/CodeQL/security/Windows validation, review-thread disposition, and separate Ready, merge and closure approvals. The retirement does not waive other required checks.

This directive supersedes all earlier review sequencing, core-reference snapshots, skills, checklists and operational records that require or permit DCOIR Review. The active `ircore.operator_preferences` record `dcoir_pr_openrouter_review_disabled_until_operator_revokes` (priority 300) retains its legacy key for compatibility; its 2026-12-03 permanent-retirement value controls.

Retain historical review evidence. The separately authorized #681/#677 removal preserves shared validation tools and deletes reviewer-only repository components; verify the default-branch merge and live GitHub settings before claiming technical removal. Credential removal remains a separate post-merge action.

## Hard rule

Review-trigger requests are operator-controlled.

Before posting or confirming any GitHub PR comment that invokes the literal `@codex` handle and asks Codex to review, act, fix, patch, implement, update, or otherwise perform PR-related work, the agent must:

1. draft the exact proposed comment text;
2. show that exact text to the operator; and
3. receive explicit operator approval in the current session.

No approval means no Codex request.

GitHub Copilot review requests are also operator-controlled. Do not request a Copilot review unless the operator explicitly approves or manually triggers that review.

DCOIR Review is retired as stated above; no request, confirmation or rerun is authorized by this approval process.

## Draft-first reviewer timing

The normal time to perform independent code review, fix findings, and resolve
review threads is **while the PR is Draft**, after cheap fail-fast checks and
the applicable internal adversarial pass, and **before** requesting Ready.
The operator may manually run the Copilot review/fix loop during Draft, or
explicitly approve a request. Other review services keep their exact
operator-approval requirements; a general request to proceed, mark Ready,
or merge is not permission to trigger a reviewer.

After a reviewer finds a defect, make and validate fixes on Draft, update
the PR description and current reviewed-head evidence, and obtain any
necessary separately approved re-review. Do not routinely request another
code review after marking Ready if there are no subsequent code changes or
new findings. Ready is for required full validation and security readback,
not the default start of code review. A substantive Ready-stage fix may require
an operator-approved return to Draft and renewed exact-head review evidence.
This sequencing never waives required review gates, checks, or approvals.

## Sequencing

After applicable internal implementation/adversarial review, use the operator-controlled independent review/fix process where required. DCOIR Review is not a prerequisite for any other reviewer or readiness decision. Retain exact-head review and finding-disposition evidence.

## Static snapshot precedence

This rule also controls interpretation of `.github/agent-governance/chatgpt_agent_core_reference.md`. That file is a repository reference snapshot, not the live ChatGPT WebUI authority surface. All legacy DCOIR Review sequencing, approval and invocation guidance in that snapshot and other mirrors is superseded by permanent retirement. The snapshot must not be used to infer permission to request GitHub Copilot or another reviewer automatically.

The existing exact-text operator-approval requirement for literal `@codex` review/action requests remains unchanged.

## Evidence references

Merely citing an already-completed Codex, Copilot, or DCOIR Review in issue text, PR text, readback receipts, or status reports is not a new review request and does not itself require approval. Avoid trigger-capable literal handles or slash commands when a non-triggering reference is sufficient.

Apply this canonical retirement and operator-approval rule even when older adapter, skill, checklist, lesson, scenario or validation mirrors have not yet been refreshed. Those mirrors cannot restore the retired gate.
