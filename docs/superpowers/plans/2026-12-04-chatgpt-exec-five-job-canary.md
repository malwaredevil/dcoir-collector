# Five-Job ChatGPT Exec Canary Implementation Plan

Date: 2026-12-04
Branch: issue-642-report-transport-contract
Starting commit: 117e69bf72b6b9503d2cd30cb9a49beae3bb436a
PR: https://github.com/malwaredevil/dcoir-collector/pull/689
Design: docs/superpowers/specs/2026-12-04-chatgpt-exec-five-job-canary-design.md

## Execution rules

- Work in the existing isolated worktree only.
- Keep source files below the repository's 15 KB connector-safe limit.
- Test first. For each behavioral contract, add a focused failing test, confirm the expected failure, implement the smallest change, and rerun the test.
- Preserve the existing local-only report publisher and all production workflows.
- Do not use DCOIR Review or OpenRouter. Do not request Copilot or external Codex review without the operator's separate approval.
- Do not provision secrets, repositories, environments, branch protections, or rulesets. Do not dispatch the workflow.
- Use small commits grouped by contract boundary. Verify every pushed commit against GitHub and record the Issue #642 receipt.

## Task 1 - Trusted workflow and environment policy

Files:
- .github/scripts/validation/prepare_chatgpt_exec_canary.py
- .github/scripts/validation/chatgpt_exec_canary_rest.py
- .github/github_actions/tools/test_chatgpt_exec_canary_preparation.py
- New focused environment-policy and REST tests.

Steps:
1. Add exact read-only REST routes for the two named environments and the attempt-one artifact list. Reject alternate names, pagination, extra query parameters, and write methods.
2. Add a policy resolver that reads the actual run and both environment records. Derive workflow ID, environment IDs, and required reviewer identity from live readback. Require the exact workflow path, main branch, matching source SHA, one user reviewer per environment, the same reviewer in both environments, self-review prevention disabled, and protected-branch deployment policy.
3. Require the configured data repository ID variable and bind it to the fixed data repository name.
4. Add a preview-preparation function that computes the exact fixed-sentinel request and claim digest without a private data token. Keep the existing full preparation path responsible for private repository, ref, tree, and blob readback.
5. Add tests for missing/duplicate/extra protection rules, wrong reviewer, different reviewers, self-review enabled, unprotected branch policy, malformed repository ID, run drift, and wrong request commit.

Representative command contract:
    python .github/github_actions/tools/test_chatgpt_exec_canary_preparation.py
    python .github/github_actions/tools/test_chatgpt_exec_canary_rest.py

## Task 2 - Five-job attempt binding and claim progress seed

Files:
- .github/scripts/validation/bind_chatgpt_exec_canary_jobs.py
- .github/scripts/validation/create_chatgpt_exec_canary_claim.py only if a contract gap requires it
- .github/scripts/validation/canary_report_git_transport.py
- .github/scripts/validation/publish_chatgpt_exec_progress_seed.py
- .github/github_actions/tools/test_canary_report_git_transport.py
- .github/github_actions/tools/test_chatgpt_exec_canary_report.py
- .github/github_actions/tools/test_chatgpt_exec_canary_jobs.py

Steps:
1. Extend the fixed job order to prepare, claim, execute, prepare_publication, finalize. Keep attempt 1 only, unique IDs, fixed hosted runner labels, exact run and SHA, successful predecessor jobs, and unstarted downstream jobs.
2. Preserve exact claim object, request-ref, repository identity, reviewer, and claim-ref readback after the create-only claim operation.
3. Add a local Git object/commit builder for exact report files. It must create a single-parent child of the observed report tip without creating or changing any remote refs.
4. Publish request-resolved and running-harness one phase at a time through publish_chatgpt_report_network.publish_network. Revalidate claim approval, claim object/ref, destination identity, and claim job binding before and after each publication.
5. Export the exact claim handoff as a separate canonical JSON file and write the progress-seed artifact directory containing only the three required report files. Task 5 wires the GitHub artifact uploads as separate seed and handoff artifacts.
6. Test all job orders, duplicate/missing/extra jobs, rerun attempts, claim races, late request-ref drift, private repository drift, report publication failure, lost acknowledgement, and exact seed file scope.

Representative command contract:
    python .github/github_actions/tools/test_chatgpt_exec_canary_jobs.py
    python .github/github_actions/tools/test_chatgpt_exec_canary_report.py

## Task 3 - Execution result and publication bundle

Files:
- .github/scripts/validation/execute_chatgpt_exec_canary_sentinel.py
- .github/github_actions/tools/test_chatgpt_exec_canary_sentinel.py
- New artifact/publication manifest helper and tests
- .github/scripts/validation/chatgpt_exec_canary_rest.py

Steps:
1. Implement only the fixed harmless SHA-256 known-answer sentinel. Require the canonical claim handoff to match the digest independently exported by the protected claim job and live attempt-one prepare/claim/execute job bindings before and after the operation. Do not accept a command or script argument and do not read a data writer token.
2. Write one canonical execution_result.json with exact schema, result, exit code, request/run/source identity, claim handoff digest, and actual execution job identity. Upload it once as the execution-result artifact.
3. Read the run-scoped artifact list through the source REST client, bound to independent first-attempt job evidence. Require exactly the expected progress-seed, separate claim-handoff and execution-result artifacts, matching IDs and upload-action digests, positive sizes, unexpired state, matching workflow run/repository/head metadata, and creation times within the corresponding jobs.
4. Download and validate the seed, claim handoff and result artifacts. Build phase-3 and phase-4 report snapshots from the exact phase-2 seed. Add the final readback marker only to phase 4.
5. Create a canonical publication manifest containing the request, claim, all prior job bindings, source artifact metadata, exact report paths, sizes, and SHA-256 hashes. Compute the publication approval digest over the manifest core without its digest field.
6. Upload the immutable publication bundle once. Export its artifact ID, archive digest, and the separate content-manifest approval digest.
7. Test artifact substitution, duplicate or missing artifacts, pagination, wrong run metadata, expired artifacts, digest mismatch, extra files, symlinks, malformed JSON, file mutation, and manifest digest mismatch.

Representative command contract:
    python .github/github_actions/tools/test_chatgpt_exec_canary_publication.py
    python .github/github_actions/tools/test_chatgpt_exec_canary_sentinel.py

## Task 4 - Separate publication approval and final network publication

Files:
- New phase-specific approval and finalization helper/tests
- .github/scripts/validation/publish_chatgpt_report_network.py only if a narrowly scoped interface correction is required
- .github/scripts/validation/canary_report_git_transport.py

Steps:
1. Add a publication approval reader that requires exactly two run approvals: the existing exact claim digest approval and a distinct exact publication digest approval. Validate each reviewer, environment ID, state, and comment. Re-read run and approval history to reject drift.
2. Re-read the exact four artifact records (seed, claim handoff, execution result, publication bundle) and verify the publication bundle archive digest, manifest digest, all report file hashes, claim handoff, and attempt-one job bindings.
3. Require the actual finalize job to be active on attempt 1 and the prepare_publication predecessor to have completed successfully.
4. Publish harness-finished and final-readback-commit separately from the immutable bundle. Preserve append-only history, concurrent unrelated changes, non-force push, no blind retries, and final remote readback.
5. Revalidate the claim and publication approvals and exact job/artifact evidence around each publication. A partial failure retains the claim and first published phase; it does not rerun execution.
6. Test wrong/duplicate/extra approvals, same environment reused, wrong reviewer/comment/digest, approval changes, stale artifact, same-request conflict, concurrent unrelated report advance, lost push acknowledgement, and final readback failure.

Representative command contract:
    python .github/github_actions/tools/test_chatgpt_exec_canary_publication.py
    python .github/github_actions/tools/test_chatgpt_report_network.py
    python .github/github_actions/tools/test_canary_report_git_transport.py

## Task 5 - Manual workflow and governance wiring

Files:
- New .github/workflows/manual-chatgpt-exec-claim-canary.yml
- .github/github_actions/tools/check_workflow_action_versions.py
- .github/github_actions/workflow_modularization_contracts.json
- .github/github_actions/workflow_inventory.json
- .github/github_actions/workflow_inventory.md
- .github/workflows/chatgpt-workflow-run-reporter.yml
- .github/workflows/reusable-validate-on-pr.yml
- .github/workflows/reusable-validate-on-push.yml
- .github/github_actions/tools/test_chatgpt_report_ci_wiring.py
- New focused workflow contract tests.

Steps:
1. Add exactly five jobs with workflow_dispatch only, fixed request ID/commit inputs, main-branch enforcement, global non-cancelling concurrency, hosted runners, and explicit least-privilege GITHUB_TOKEN permissions.
2. Keep the App private key only in the claim and finalize environments. Mint repository-restricted Contents-write tokens in those jobs only. No App token or private key in prepare, execute, or prepare_publication. Upload the progress seed and claim handoff as separate artifacts. Only the seed artifact contains the three report files. Downstream jobs bind exact artifact IDs and provenance.
3. Pin actions/checkout v7, actions/upload-artifact v7, actions/download-artifact v8, and actions/create-github-app-token v3.3.0. Add the create-token action to the minimum-major audit.
4. Add the new workflow contract and family, increment primary workflow counts, regenerate the inventory, and add the workflow name to the completed-run reporter allowlist.
5. Add every new standalone test to the exact report transport test step in both PR and push validation. Extend the CI wiring test so a missing, reordered, duplicated, or failure-suppressed test fails.
6. Add tests for five-job dependencies, environment placement, secret isolation, token permissions, artifact handoffs, exact approval strings, workflow_dispatch-only triggers, and absence of production workflow changes.
7. Run the workflow inventory builder in generation mode, then run its check mode. Run the workflow action audit, consistency drift audit, modularization contract audit, and YAML parser tests.

Representative command contract:
    python .github/github_actions/tools/test_chatgpt_report_ci_wiring.py
    python .github/github_actions/tools/build_workflow_inventory.py
    python .github/github_actions/tools/build_workflow_inventory.py --check
    python .github/github_actions/tools/check_workflow_action_versions.py
    python .github/github_actions/tools/check_workflow_consistency_drift.py
    python .github/github_actions/tools/check_workflow_modularization_contracts.py

## Task 6 - Final verification and Draft PR readback

1. Run every new and affected existing test suite on native Windows and WSL/Linux.
2. Run Python compilation, YAML parsing, workflow action audit, workflow consistency drift, inventory freshness, and modularization contract checks.
3. Perform the internal hostile review pass over environment/API identity, artifact provenance, approval normalization, job ordering, claim creation, report publication, cancellation, lost acknowledgement, and cross-job secret isolation. Fix and retest every valid finding.
4. Confirm the working tree is clean, every new source file is below 15 KB, and only the planned files changed.
5. Commit and non-force push small verified batches to the existing branch.
6. Read back the exact commit, PR #689 state, changed-file set, and all exact-head GitHub Actions run IDs, job/step conclusions, and artifacts. Keep PR #689 Draft.
7. Update the PR description and Issue #642 Supabase work-item/readback receipt. Record that no live provisioning, credentials, dispatch, independent review, Ready, or merge occurred.

## 2026-12-09 review correction

Use the destination-protection attestation in the approved design's correction section.
The source-only fix keeps Contents-write App credentials, requires independent
operator GET-only verification and both exact protection-bound approvals, and
wires the executable destination regression suite into both full CI workflows.
The protected operator must reverify the exact snapshot before both approvals;
no live provisioning, credential elevation or dispatch is authorized here.
