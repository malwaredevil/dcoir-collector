# ChatGPT Exec Five-Job Canary Design

Date: 2026-12-04
Status: Approved by operator for implementation in Draft PR #689
Scope: Source-only workflow and validation implementation. No live provisioning, credential setup, dispatch, Ready transition, or merge.

## Goal

Add a manual, fixed-sentinel canary workflow that proves the separate private data repository claim and report-publication path without changing the existing production ChatGPT Exec workflow. The design has five jobs so the final report digest exists before the protected final-publication approval is requested.

## Five-job sequence

1. Prepare
   - Runs without the private data-repository App key.
   - Verifies the actual workflow-dispatch run, source repository, main ref, workflow path and SHA, first attempt, actor, and the two environment configurations.
   - Reads the configured private data-repository ID from a nonsecret repository variable.
   - Validates the supplied request ID and commit format and computes the exact fixed-sentinel request bytes and initial claim approval digest.
   - Writes the exact claim approval comment instruction to the job summary.
   - Does not read or mutate the private data repository.

2. Claim
   - Uses the protected chatgpt-claim-canary environment.
   - Receives the short-lived App token only after the environment gate. The token is restricted to the private data repository and Contents write.
   - Revalidates the request branch and canonical fixed-sentinel request object, the source run, the exact attempt-one job binding, and the exact claim approval comment.
   - Creates and reads back the immutable claim object and create-only claim reference.
   - Publishes the first two report phases, request-resolved and running-harness, to the private report branch.
   - Uploads the exact three-file two-phase progress seed artifact and the canonical claim handoff as separate artifacts. Exports their exact IDs and archive digests, and the canonical handoff content digest as a separate trusted job output.

3. Execute
   - Has no private data-repository writer credential and no App private key.
   - Verifies the actual first-attempt prepare, claim and execute jobs, the canonical claim handoff against the independent claim-job output digest, source run, and claim approval before and after the fixed operation.
   - Runs only the fixed harmless SHA-256 known-answer sentinel. It does not accept or execute an arbitrary command or script.
   - Produces one canonical execution-result artifact containing the fixed operation, result, exit code, request/run identity, claim handoff digest, and actual execution job binding.
   - A sentinel failure is recorded as a result for the final report. An authorization or artifact-integrity failure stops the workflow.

4. Prepare Publication
   - Runs without the private data-repository App key.
   - Downloads the exact progress-seed, claim-handoff and execution-result artifacts by ID.
   - Reads the source workflow artifact API and validates artifact IDs, names, digests, sizes, expiry, run identity, source SHA, and creation chronology against the actual claim and execution jobs.
   - Validates the claim handoff, first-attempt job bindings, and fixed execution result.
   - Builds the exact final report snapshots for harness-finished and final-readback-commit, including the final readback marker.
   - Creates a canonical publication manifest covering the result, request, claim, job identities, source artifact metadata, report paths, and hashes of every report file.
   - Computes the publication approval digest from the canonical manifest and writes the exact approval comment instruction to the job summary.
   - Uploads one immutable publication-bundle artifact. Its archive digest and artifact ID are checked separately from the content-manifest digest.

5. Finalize
   - Uses the protected chatgpt-report-canary environment. The environment approval occurs only after the publication digest is visible in the previous job summary.
   - Receives the short-lived App writer token only after approval.
   - Re-downloads the exact publication bundle and independently verifies its artifact metadata, canonical manifest, report file hashes, result artifact, progress seed, claim handoff, run identity, and all first-attempt job IDs.
   - Reads the run approval history and requires exactly two approvals: the original claim approval and a distinct publication approval containing the exact publication digest comment, both from the configured required reviewer and their respective environment IDs.
   - Publishes the final two report phases through the existing network publisher, preserving append-only history, non-force update, concurrent-change reconciliation, and remote readback.
   - Retains claim and partial report evidence on failure. It never re-executes or recreates a claim on an uncertain outcome.

## Trust and credential boundaries

- The manual workflow is workflow_dispatch only and requires the main branch and exact trusted workflow SHA.
- The request schema remains fixed to the harmless sentinel. There is no command or script input.
- The first-attempt job API endpoint is read with the source repository GITHUB_TOKEN.
- The source GITHUB_TOKEN is read-only for contents and Actions.
- The App private key is available only in the claim and finalizer protected environments. App tokens are restricted to the one private data repository and Contents write. Tokens are job-scoped and revoked by the token action.
- Prepare, Execute, and Prepare Publication never receive the App private key or data-repository writer token.
- The two protected environments must have one required user reviewer, the same reviewer identity, self-review prevention disabled for the documented single-operator model, and a protected-branch deployment policy. The workflow reads and validates the environment configuration and fails closed when it is absent or different.
- The private data-repository ID is supplied as a nonsecret repository variable and is checked against the live repository readback.
- The data repository, App, installation, secrets, environment rules, branch protections, and ref rulesets are not created or modified by this PR.

## Failure behavior

- Missing or ambiguous environment protection, incorrect reviewer, unprotected source branch, wrong request ref/object, wrong run/job identity, rerun attempt, missing artifact, artifact digest mismatch, malformed manifest, changed approval, existing claim, lost claim acknowledgement, same-request report conflict, failed push, or failed remote readback is a hard failure.
- An uncertain create or publication outcome is reconciled by exact readback. No blind retry, claim deletion, force push, or request re-execution is permitted.
- A failure after claim creation retains the claim and all available partial report evidence.
- The final report is published only after the second exact-digest approval.

## Validation and release boundary

- Test each contract with red-green tests, including malformed inputs, duplicate and missing approvals, wrong environments and reviewers, artifact substitution, changed job IDs, late ref movement, lost acknowledgements, and all four report phases.
- Wire standalone tests into the existing PR and push validation suites and update the workflow audit, inventory, modularization contract, reporter allowlist, and action-version audit.
- Keep PR #689 Draft during implementation. Read back the exact-head CI runs and source blobs after each grouped push.
- The workflow is not live-dispatchable until it is present on the default branch and separately provisioned configuration and protection are verified.
- Live provisioning, secret delivery, live dispatch, independent review, Ready, and merge remain separate gates.

## Out of scope

- Existing production Exec, Apply-In, Stage-Out, reporter, cleanup, and retention workflow behavior.
- Any real command or script execution.
- Creating the private data repository, GitHub App, installation, environment secrets, environment rules, branch protection, or data ref rulesets.
- Live canary dispatch or production routing changes.
