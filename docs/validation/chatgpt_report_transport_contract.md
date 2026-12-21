# ChatGPT report transport migration contract and implementation plan (#642)

> **For agentic workers:** Implement each approved task with a bounded TDD cycle, independent source readback and the repository's Draft-review/Ready/merge lifecycle. Later workflow, credential, branch and ruleset changes require separate operator authorization. Do not execute this plan as blanket approval.

**Goal:** Remove operational state publication from maintained-source main so exact-head merge enforcement can become mandatory without interrupting the existing operator lanes.

**Architecture:** Keep trusted workflow and tool source on main. Separate immutable approved request data from append-only report publication and from source-changing PRs. Publish only validated data with a trusted, least-privilege writer; independently verify the actual remote state.

**Tech stack:** Existing Git, GitHub Actions, Python validation helpers, Windows PowerShell 5.1/PowerShell and GitHub/Supabase readback contracts.

**Spec:** [Approved #642 architecture design](https://github.com/malwaredevil/dcoir-collector/issues/642#issuecomment-7407544294) and [PR validation lifecycle](pr_validation_lifecycle.md).

## Status and scope

Read-only source baseline: main b52acef054b68d90e721b89b1055bf5c456bff38; Slice 1 local-pilot head fe1f11b8172a9586f31e31618d82bf989d327939. This document proposes the production migration contract; it does not establish a deployed branch, trusted authorization service, live canary or merge enforcement.

The three standalone local contracts in .github/scripts/validation validate complete candidate trees, one Exec request's four progress transitions, and nonforced publication/reconciliation on an explicitly matched protected local bare remote. The local publisher is deliberately file-transport-only. Its tests demonstrate local Git behavior, not GitHub authorization or enforcement. Its caller supplies the approved immutable proposal; it does not create operator approval. Do not remove the local-only guard to turn it into a network publisher.

## 1. Authority and ref separation

Use the following proposed roles. No new remote ref has been created.

| Role | Proposed ref and contents | Authority |
| --- | --- | --- |
| Maintained source | refs/heads/main; trusted workflow/tool code, canonical docs and source | Reviewed and qualified PR only after enforcement; no report-bot or general direct-push bypass |
| Operational requests | Dedicated fixed data ref, working name refs/heads/chatgpt-requests | Authorized submitter and separate immutable approval/claim binding; never select this ref as workflow-code checkout |
| Operational reports | Fixed refs/heads/chatgpt-reports; request-scoped reports, approved bounded summaries and explicitly typed output bundles | Trusted report writer; no arbitrary command execution, workflow definitions, source changes or unrelated paths |
| Product changes | Approved source branch and PR | Existing source-change/review/validation/merge approvals |

A data-only bootstrap tree avoids copying workflow definitions or maintained source into the report ref. Preserve existing historical main reports in place; migration must not rewrite history. A report ref is not a trusted execution ref. The existing agent-ops ref is a legacy request source, not a grant of authority by name. No ref creation, bootstrap, credential delegation, cutover or protection mutation is approved by this document.

A trusted main workflow must start from a permitted event with verified repository identity, workflow identity, actor and exact trusted source commit. For the initial canary, prefer an explicitly authorized workflow_dispatch on main with the immutable request commit/path as data inputs, not dispatch on the request/report ref. Verify native workflow semantics and permissions before implementing any push-trigger replacement. Do not use pull_request_target or privileged workflow_run to execute untrusted PR, request-ref or artifact code. A later source commit is not a substitute for the authorized one. Pin the executed trusted source and verify it before execution.

For every request, the trusted approval/dispatch lane must independently establish and bind the following immutable tuple:

- Repository identity, permitted workflow and operation scope, trusted workflow/source SHA, and request-data ref.
- Canonical request ID, exact request commit SHA, permitted repository-relative request path, Git blob identity and digest of the request bytes. Require regular data entries, portable names and canonical paths; reject traversal, aliases, symlinks, gitlinks, duplicate keys and mismatched path/request ID.
- Exact approved operation and arguments/options, including command/preview and resolved script bytes when Exec is authorized, source target/base for Apply-In or Apply-Patch, Stage-Out paths, or artifact run/ID/subpath for artifact readback. A script referenced by path must come from the approved immutable commit and have its bytes verified, not be resolved from a moving ref or arbitrary checkout.
- Approval identity, approval time and provenance from a separately trusted operator-controlled authorization/dispatch record. The payload's operator_approved flag, approved_at_utc, branch name or self-supplied digest is not independent authorization. Retain all existing checks until the replacement proves equivalent or stronger.
- Exact run ID and attempt at execution, and an atomic durable single-consumption claim. Establish the claim before any command or source-changing effect. Ordinary workflow concurrency, a report file, or request removal alone is not proof of single execution.

Fail closed on missing, inconsistent, reused, superseded or unauthorized evidence. Avoid passing unchecked request text into shell interpolation or GitHub expression evaluation. A request may intentionally authorize script execution, but the request/script is data until the exact approval and scope are verified. Preserve existing sanctioned execution behavior; identify commands needing elevated access explicitly and do not give arbitrary request commands the report writer's repository-write credential. Isolate execution from publication with least-privilege permissions. Treat command output and third-party artifacts as untrusted data; sanitize and bound them before public repository publication. Never expose credentials or unrestricted full output in report commits.

The production writer must use a trusted destination configuration and the exact fixed report ref, compare full candidate trees, publish one nonforced update, and verify remote identity, ancestry, scope and expected blob hashes. Protect the report and request refs against deletion/force and unauthorized writes. Main protection must not grant a general contents-write bypass. A GitHub Actions app identity or repository-wide token by itself is not a path-specific authorization boundary. Prove credential separation and live server-side enforcement before enabling the writer. If existing GitHub controls cannot establish the boundary, stop for a narrower trusted issuer design; do not broaden permissions to make a canary pass.

## 2. Execution, reruns and publication

The current Exec source contract is .github/scripts/Resolve-ChatGptExecRequest.ps1 and .github/operator_tools/github_desktop_lane/scripts/Invoke-DcoirActionsExecHarness.ps1; it can resolve a request from a dispatch path or push diff and expand a script_path. It must not be used as evidence that the new immutable authorization tuple is enforced today. Its current staged-request sample includes operator_approved, approved_at_utc, approved_command_preview and command. The new authority binding must verify the exact bytes before expansion; record the effective command/script identity.

Separate execution identity from publication attempt:

1. Acquire the durable claim for the authorized request before executing. A transport retry or a workflow rerun must never automatically execute the same command again. Claim loss, cancellation, timeout or unknown command outcome is a reconcile-before-retry state, not permission to reexecute.
2. Within one approved run/attempt, the four Exec phases are request-resolved, running-harness, harness-finished and final-readback-commit. Preserve all prior JSONL bytes and append exactly one record per qualified transition; bind report, progress history, latest marker and final marker to the same request/run/attempt/event identity. Separate the trusted source SHA from request SHA and report commit SHA in the integration receipt. An identical qualified already-published transition is idempotent.
3. Reconstruct only approved blobs against the observed destination in a temporary index; never stage mixed product changes. Permit unrelated requests to advance but refuse unseen changes to the same request, including change-and-restore. Bound retries and ancestry walks. A failed push is uncertain until remote readback establishes actual outcome. Do not blindly retry, force, or reset remote state.
4. Distinguish a harness result from publication completion. The current heartbeat producer reports success/failure at harness-finished before the final commit, and the current Wait-ChatGptWorkflowReport.ps1 exits on the first terminal result. The migrated consumer must require the expected final marker plus exact remote publication proof for final completion; it may report harness outcome earlier. A final report and request cleanup must not claim success if required publication is unverified.
5. For a different run attempt or fresh execution, require a new explicit authorization with a fresh request identity, or a separately designed attempt-indexed history and supersession contract. The current transition validator rejects cross-attempt history and is not a generalized replay tool. The initial canary uses one request and one execution only. Never reuse an ID simply because retention removed its files.
6. Keep required publication failure nonzero and explicit. Best-effort heartbeat failure may be an explicit non-success receipt but cannot release a claim, consume the request or constitute final completion. Use a recoverable final publication path after confirmed execution; no duplicate command run to recreate a missing report.

### Terminal readback qualification (source-only increment)

The pure Python interface in
`.github/scripts/validation/validate_chatgpt_report_readback.py` adds a
terminal-only qualification boundary for a prospective migrated Exec reader.
It takes a caller-selected `ReportRoute` (repository ID, owner/repository and
fixed report ref), the exact expected final publication commit and existing
request/run/attempt/event binding, and a `ReportObservation` containing the
independently observed repository/ref and tip before and after immutable
object acquisition. The caller must acquire these observations using its
trusted authenticated read-only lane, fetch the exact objects and bind the
expected commit to independently approved publication evidence. Neither
the report itself nor a self-declared marker establishes those expectations.

The validator performs no network access, ref update, credential access,
authorization or cleanup. It checks the complete final append with the
existing candidate and transition validators, validates the canonical
request subtree and all direct bounded regular report leaves, requires the
four ordered phases and consistent final marker, and verifies unchanged
request scope along the single-parent ancestry to the stable observed tip.
Unrelated advances can be accepted; same-request changes, including
change-and-restore, are rejected. The result is explicitly
`publication_status=verified_against_observation` with the exact report
blob identities and separate `execution_result`, exit code and artifact
name. A verified failure is still a failure. Missing, malformed, unstable
or mismatched evidence raises the existing `ContractError`; no fallback
route or earlier harness-finished status counts as terminal publication.

This contract does not authenticate the supplied observer or prove that
its observation is fresh, and is not a production publisher or a replacement
for independent live readback and authorization. The current PowerShell
poller, source-main reports, existing workflows and canary remain unchanged.
The real-Git regression cases extend
`.github/github_actions/tools/test_chatgpt_report_transition.py`, which is
already executed by the full PR/push report-contract test step. The new
reader is not wired to live routing or cleanup in this increment.

### Production authorization proposal qualification (source-only increment)

The separate `.github/scripts/validation/validate_chatgpt_exec_production_authority.py`
interface deliberately supports only **offline-fixtures-v1**. It does not
replace the legacy Exec authority or the fixed-sentinel canary. Neither its
proposal nor its approval-binding receipt is an execution permit.

`prepare_proposal(source_repo, data_repo, policy=..., dispatch=...)` requires
independently trusted policy and dispatch identity and trusted immutable
object acquisition. It binds the reviewed source commit and exact workflow
blob/hash, numeric source/data repository and workflow identities, actor
and first-attempt run, fixed request/report refs, distinct approval
environments, independently attested protection digest and the complete
credential-free fixture profile. The canonical policy digest is independently
matched to the dispatch. Production and canary routes are distinct;
`prod-` request identities are portable lowercase segments.

The narrow new request schema requires canonical JSON and all explicit
options; it accepts no self-approval flags, preview, arbitrary command,
unknown fields, or implicit legacy defaults. Initial typed fixture operations
are `sha256-input` (one bounded declared data input) and
`direct-script-fixture` (one direct PowerShell script data leaf with exact
trusted profile hash, bounded arguments and declared inputs). These are
qualification-only representations, not an implementation of a sandbox or
a general script capability. Neither fixture script nor input is executed.
Inputs are direct request-scoped txt/json leaves, at most four, with exact
declared SHA256. Request bytes are bounded at 8 KiB, each script/input
at 16 KiB, arguments at eight portable printable strings, timeout at 120
seconds and retention at three days. These limits are fixture decisions,
not production compatibility claims. The entire small data snapshot is
reconstructed as Git trees from its declared regular blob leaves; reject
extra files, directory entries (including empty trees), aliases, wrong
modes, corrupted or mismatched object bytes. Workflow object identity
and ancestor trees are checked separately in the trusted source store.
Data tree objects are bounded at 16 KiB before traversal; recursive source
tree enumeration is bounded at 2 MiB.

The versioned proposal digest binds canonical policy, dispatch, complete
request bytes and parsed options, exact script/input blob and byte
identities, and the stable claim reference. The latter is scoped to source
repository ID and canonical request ID, not run or proposal digest. A
matching reference name in another repository is not a distributed
uniqueness guarantee; production must provision one fixed claim store and
preserve claims across any migration.

`verify_approval_evidence(..., expected_proposal_sha256=..., before=..., after=...)`
reconstructs the proposal and checks two independently acquired compact
observations of the exact route/request tip, policy/protection digests,
active first-attempt run, actors and complete single protected review.
The exact proposed approval comment is
`approve-chatgpt-production sha256:<proposal digest> protection sha256:<protection digest>`.
This is an offline format contract, not an active workflow instruction.
The two compact observations must be identical and match the trusted
policy, including reviewer and claim environment. The expected digest
must come from independent trusted preparation, never from untrusted
request bytes or a supplied approval string alone. No approval timestamp
is inferred. A successful receipt is `approval_bound_offline` with
`execution_authorized=false`; neither authenticity nor freshness of
caller-supplied observations is established by this function.

The caller still needs a qualified live policy resolver, authenticated
approval/protection acquisition, atomic distributed claim creation and
fresh job-bound admission, actual isolated capability execution, typed
publisher and final readback. This increment has no CLI, network access,
claim mutation, command invocation, credential access, workflow wiring,
data repository provisioning or production routing change. Existing
authority and canary paths remain untouched. Tests extend the already
wired `.github/github_actions/tools/test_chatgpt_exec_authority.py` suite.

### Production policy and approval evidence acquisition (offline increment)

`resolve_chatgpt_exec_production_policy.acquire_production_evidence` consumes
separately trusted pins, not request-selected policy or routing. The pins
contain the complete expected production policy, independently bound dispatch
fields (excluding the derived policy digest), distinct protected environment
names, explicit reviewer self-review setting and the separately pinned canary
repository ID. The expected production protection digest must already come
from an independently trusted administrative attestation; a matching API
response alone must never establish this pin. The adapter returns the exact
policy and dispatch schema consumed by the landed proposal validator.

Three injected response readers (source, data and separate administrative
view) receive only internally constructed GET paths and no request bodies.
Each must return a typed `ReadResponse(status, body, complete)` with explicit
successful complete bounded JSON bytes (64 KiB maximum before parsing, then
the existing structural bounds). Redirects, missing/partial/oversized
responses, duplicate keys, malformed types and ambiguous inventory fail
closed. The complete flag is a contract with a future qualified transport,
not proof that pagination, identity, authentication or freshness were
independently verified. There is deliberately no HTTP implementation or
credential acquisition in this increment.

Each of two observations checks the pinned first-attempt active run and
human actors, source/workflow identity and immutable file blob, protected
main, both named environments with the expected reviewer and explicit
no-admin-bypass policy, and private nonfork active data repository and exact
frozen request tip. This narrow fixture lane requires the observed main
tip to equal the pinned source commit; it does not yet support ancestry-
aware qualification after source main advances. Local immutable object
validation still verifies workflow and request bytes, not just API metadata.

The separately supplied administrative view must expose the exact two
active repository-owned report-branch and claim-tag rulesets, explicit
empty bypass lists, exact ref coverage and required rule types. Unknown,
inherited, incomplete or additional rulesets are rejected in this narrow
fixture lane. The canonical versioned protection digest includes both
complete bounded environment records and the normalized destination
projection, including ruleset IDs and full-precision UTC revision times.
An unrelated report tip advance is allowed and is not included in that
digest. This fixture projection is not a claim that all live GitHub
response shapes or privilege boundaries have been qualified.

Preparation requires an empty complete approval history; later acquisition
requires a separately supplied expected proposal digest and one matching
protected review. Both compact observations must match; active run reads
bracket the entire evidence-read interval. This is not an atomic snapshot,
does not detect every change-and-restore or change after the final read,
and cannot authenticate a reader. For approval, pass the returned policy,
dispatch and before/after observations to the existing
`verify_approval_evidence` with the independently prepared expected digest,
which requalifies exact immutable request, script and input bytes. Neither
the acquisition result nor the subsequent offline binding receipt is an
execution permit; both explicitly deny execution authorization.

Actual production policy/route pin provisioning, runner/workflow context
attestation, authenticated complete response acquisition, live administrative
and least-privilege separation, atomic claim/admission and execution
isolation are still separate qualification gates. No live claim, execution,
network transport, workflow, canary scope, credential or protection changes.
Regression cases use synthetic GET responses and the existing real-Git
fixture suite, without changing its CI entry point.

### Production read-only HTTPS transport (source-only increment)

`chatgpt_exec_production_rest.create_production_readers` constructs the
three GET callables consumed by the landed evidence acquisition adapter.
It makes no request at construction. The independently supplied trusted
pins and two pinned ruleset IDs define immutable exact endpoint sets.
The source role can read only the identified run, approvals, workflow,
immutable workflow metadata, protected main and two named environments;
the data role only the pinned repository and frozen request ref; the
administrative role only that repository, report branch, ruleset inventory
and two preselected ruleset details. Response-selected new rule IDs,
alternate routes, absolute URLs, query variations, traversal, request
bodies and every non-GET method fail before a connection is opened.

The constructor requires three distinct caller-supplied scoped credential
strings. This local restriction does not establish their actual server-side
privileges. No credential lookup, minting, logging, or environment-based
credential selection is implemented. Each request uses a fresh direct
HTTPS connection to api.github.com, verified certificates and hostname
with the runtime trust store, minimum TLS 1.2, and a 15-second per-operation
socket timeout. The TLS context deliberately does not enable the ambient
SSLKEYLOGFILE option. No proxy selection, redirects, automatic retries or
connection reuse. Runtime trust roots, networking and credential scope
still require separate live qualification. The timeout is not a total
wall-clock or DNS resolution bound.

The response reader requires CRLF-terminated status and header lines,
HTTP/1.1 status 200, strict supported JSON
media type and unambiguous content length or chunked transfer encoding.
It rejects duplicate framing headers, folded/malformed headers, nonidentity
content encoding, Link, Location, Content-Range and Trailer headers,
oversized or incomplete bodies, malformed chunks, extensions/trailers,
duplicate JSON keys, malformed bounded structures and truncation flags.
Body size is at most 64 KiB, at most 4096 nonempty chunks; parsed header
name/value size is capped at 32 KiB after standard-library header parsing
(which has its own bounds). It returns the original complete framed JSON
bytes as `ReadResponse(200, body, True)`. The single-response framing and
local parsing checks are not a complete raw HTTP grammar or proof that
GitHub supplied every necessary record; reject pagination in this first
lane rather than aggregate pages. Errors are normalized without echoing
sensitive response content or retrying. Connections and responses are
closed on success and failure.

Offline tests replace the HTTPS connection with synthetic raw HTTP
response fixtures, including end-to-end proposal/approval binding, role
and path substitution, ruleset ID injection, immutable pin snapshots,
TLS context/credential routing checks, redirects, timeouts, framing and
size bounds. No real production request or actual credential is used.
The existing canary REST transport and mutation endpoints, offline
authorization/evidence interfaces, workflows and protection configuration
remain unchanged. A future separately approved live read-only qualification
must establish actual authentication, completeness, privilege separation,
pin provenance and response compatibility. This source-only increment
does not authorize execution or establish continuous freshness.

### Production single-consumption claim transition (offline simulation)

The separate claim module recomputes the immutable proposal and independently
supplied protected approval binding using the existing fixture-only authority
validator. The fixed route is independently pinned by repository name and
numeric identity. The claim reference is derived by that validator from the
source repository identity and case-folded request ID, not from the run,
attempt, or approval digest. New approvals and runs cannot consume the same
key twice in one store.

The canonical record wraps the exact approval binding, identifies the pinned
destination, and explicitly denies execution authorization. Derive the
regular claim.json blob, single-entry root tree, and root commit identities
from exact bytes using Git's object hash convention. Commit author/committer
metadata and timestamp are fixed synthetic fixture values, not evidence of
a real approval or creation time. No Git objects or refs are written.

The in-process simulated store is fixed-route, thread-safe, and has no
network client, credentials, deletion, reset, or persistence. It uses
a lock for atomic create-if-absent, and stores immutable field tuples;
each read reconstructs a separate record to prevent readback/expectation
aliasing. Its scope is one store instance only. It is not proof of actual
distributed atomicity, durability, GitHub enforcement, or global uniqueness.

The transition verifies fresh caller-supplied fixture observation pairs
before checking absence, again immediately before the single atomic create,
and again after exact acknowledgement and separate object readback. Each
verification recomputes the immutable proposal and compares the entire
approval binding. Wrong route, missing/changed evidence, inactive or rerun
context, existing claims, race losses, malformed or uncertain acknowledgements,
mismatched readback, and post-create evidence drift fail closed. After an
ambiguous attempted create or failed post-create qualification, preserve
any record and quarantine the key in this store; an uncertain missing record
is not absence. No automatic retry or rollback. The successful receipt
result is claimed_offline_simulation with execution_authorized=false.
The separate readback is a distinct simulated store operation, not
independent live server authentication. Observation comparisons are not
continuous freshness, a transactional snapshot across the evidence and
claim systems, or proof against all intervening changes.

Offline tests include exact Git object identity comparison, no Git mutation,
new run/attempt replay, pinned-route substitutions, concurrent attempts
with one winner, unknown outcomes with and without a stored record, readback
mismatch and alias corruption, detached input pins, cancellation and otherwise
valid-but-different evidence before/after creation. Fixed canary behavior
and existing HTTPS readers remain unchanged. Actual production claim store
provisioning, immutable claim preservation across migrations, server-side
fresh-create protection, independently authenticated live readback and
permission separation, job-bound admission, isolated execution and typed
publication require separate approval and qualification. Do not use a
simulation receipt to invoke execution, publish, or clean up a live request.

### Production job-bound admission contract (offline simulation)

The separate admission module requalifies the immutable proposal and approval
binding with the existing authority validator. A prior claim handoff is data,
not authority: its entire canonical receipt must equal the independently
reconstructed receipt, and the exact claim object must be read back from the
same fixed-route simulated store. A visible record created during an unknown
or failed claim transition is not admission-eligible. The store marks a claim
qualified only after the existing fresh-create, separate object readback and
final approval-evidence checks have succeeded.

The caller supplies independent synthetic positive integer job and runner
identity pins; these must not be selected from the presented handoff. The
expected running job observation binds the fixed offline execution job name,
source repository identity, exact source/workflow/blob, first run/attempt,
frozen request and repository route, capability profile digest, proposal,
claim reference/commit and complete approval-binding digest. The canonical
claim commit binds the data-only blob and tree; the reconstructed handoff
binds all three object identities and exact record digest. Require the exact
in-progress job, with no terminal conclusion. No caller-selected execution
credential or arbitrary operation is accepted.

Two fresh fixture observation pairs bracket the separate claim readback.
Each pair contains the approval observation and the job observation. The
existing approval validator recomputes immutable request, script and input
byte bindings; changed or missing observations, cancellation, substituted
jobs/routes, forged handoffs and valid-but-different approval evidence fail
closed. Inputs are detached before invoking the fixture observation adapter.

The same in-process store lock checks qualification, quarantine, exact
stored claim object and absence of prior admission, then consumes the
admission once for the request claim. It records only the job observation
digest, not an executable permit. Require an exact acknowledgement and
separate admission state readback. Preserve the claim on uncertain outcomes
and quarantine the key rather than retrying or undoing consumption. Detach
object arguments at store boundaries to prevent adapter alias corruption.
Concurrent simulated admissions have one winner; a failed claim with a
visible object, absent store state, replay or another job cannot succeed.
The returned receipt is admitted_offline_simulation and always contains
execution_authorized=false.

Tests use inert real-Git fixtures and synthetic job/approval observations,
including missing/forged handoffs, unknown claim acknowledgements with visible
records, changed jobs/pins/approval, malformed pairs, cancellation, concurrent
admission, missing acknowledgement before/after state mutation, mismatched
readback and adapter alias corruption. The store is trusted fixture code,
not a security boundary against arbitrary Python code in the same process.
No durable or cross-process admission state, real job attestation, continuous
freshness, authenticated server readback, actual execution, credential access,
job dispatch, publication, cleanup or workflow integration is established.
Real distributed claim enforcement, migration preservation, protected
job identity, isolation and typed publication require separately approved
qualification. Never use either simulation receipt to grant live execution.

### Production four-phase report contract (offline simulation)

`chatgpt_exec_production_publication.py` is a separate fixture-only
publication and consumer-readback contract. It recomputes the immutable
proposal and supplied protected approval binding, derives the exact pinned
synthetic job and claim object, compares the full admission receipt, and
requires a separate read of the completed admission qualification from the
claim store. Merely visible, unqualified or quarantined admission state is
not report authority. Qualification is recorded only after the admission
acknowledgement and separate readback succeeded.

The simulated writer pins the production data repository ID/name and fixed
report ref. It appends exactly one of the four existing ordered phase names
to a request-scoped immutable history. Early phases have no terminal
outcome. Harness-finished and final-readback-commit require the same bounded
integer exit code, derived result, and optional artifact SHA-256. A typed,
canonical fixture bundle contains direct history, latest marker, report and
only at the fourth phase a final marker. Each entry binds request, source,
run/attempt, approval, claim and admission identities and has independently
recomputed history, bundle and synthetic ref-chain SHA-256 identities.
No free-form output, arbitrary paths or executable payloads are accepted.
The generated fixture bytes intentionally do not claim legacy PowerShell
wire-format compatibility or production output sanitization qualification.

The append-only lock-based store permits up to 128 simulated unrelated ref
advances between scoped phases or after the latest phase, while retaining
every scoped phase parent and commit in the bounded ancestry proof. It refuses
same-scope changes, unqualified prior phases, old/unproven ancestry, duplicate
phase attempts and uncertain acknowledgement or inconsistent readback. The independent
readback checks the complete scope and ordered parent/commit membership in
the separately observed synthetic ref chain. Ambiguity quarantines the
request scope, preserves any visible bytes and never automatically retries
or reexecutes. Concurrent changes between separate evidence reads may
fail closed. Phase publication returns a phase-verified receipt, including
for phase four. The separate consumer requires all four qualified phases and
the exact phase-four receipt before returning a final-verified receipt; a
harness result (even success) is not publication completion. A verified
failure outcome remains failure.
Receipts deny live execution, real publication and cleanup authorization.
Existing RequirePush behavior and fixed-sentinel canary remain untouched;
the simulation throws explicit failure on uncertain or invalid publication.

The store is in-process only and the unrelated-advance operation is a
synthetic separate namespace, not a second live publisher. Synthetic
SHA-256 identities are not Git object IDs. This does not establish actual
GitHub concurrency, server-side atomicity, protected refs, authentication,
distributed durability, provenance or credential separation. Live
publication/consumer compatibility, explicit RequirePush failure handling
at integration, bounded output sanitization, recovery/reconciliation and
request cleanup require separately approved qualification. No production
routing, workflow, permission/protection, token or execution changes.

### Offline legacy wire and consumer compatibility bridge

`chatgpt_exec_production_compatibility.py` combines the separately qualified
production publication fixture with the existing real-Git transition and
terminal-readback validators. It requires four independently supplied legacy
phase commit SHAs, a stable independently supplied repository/ref observation,
and the exact simulated phase-four receipt. It reconstructs the approved
fixture binding and derives the legacy request, run/attempt, source SHA/ref,
workflow and report route. Each local Git phase must be the exact ordered
one-record append; between them only bounded, unchanged-scope ancestry is
accepted, including unrelated advances with no same-scope ABA change.
The final reader revalidates the final marker, complete history, exact regular
report blobs and stable final ref observation. The bridge checks actual legacy
polling pointers, run URL and polling metadata at every phase, rejects line
separators with different Python/PowerShell interpretations, and requires the
v2 final marker bounded artifact policy and timestamp not preceding the
final phase. The fixture accepts only four typed direct leaves; arbitrary
summary or artifact-readback trees are out of scope.

The synthetic publisher must independently verify its complete final
publication at consumption. The legacy outcome, canonical exit code and
independently pinned artifact name must match that qualification, and
independently supplied bounded fixture artifact bytes must match its SHA-256
(or both name and bytes must be absent). The bridge models RequirePush as
satisfied only after both readbacks; an early terminal harness result, stale
or contradictory evidence or uncertain publication raises a contract error.
Verified harness failure remains workflow failure even when publication is
verified. Every receipt explicitly denies execution, real publication and
request cleanup authorization.

Cross-platform tests call the existing Python progress writer in temporary
fixture directories and model the final PowerShell marker/layout as data.
Additional native Windows PowerShell 7 tests copy the exact existing finalizer
and writer into a disposable fixture, use an allowlisted subprocess environment
with a pinned synthetic request/run/source/outcome, and explicitly disable
request cleanup. They verify the inert request bytes remain unchanged and
qualify the real finalizer's generated direct-leaf files through the same
four-phase local-Git and synthetic-publication bridge for success with a
fixture artifact and failure without one. Missing and contradictory final markers are rejected
after a successful qualification of those actual output bytes. These tests run
in the existing authority suite on Windows; missing PowerShell 7 fails the
Windows tests, while non-Windows runs explicitly skip the native-only cases.
They do not execute request payloads or qualify Windows PowerShell 5.1.
Local Git fixture objects are not remote observations.
The existing poller still accepts a terminal result without requiring final
readback, and is intentionally unchanged. The bridge does not prove live
finalizer invocation or GitHub server-side provenance,
artifact access/sanitization, freshness beyond supplied observations,
distributed durability, production routing, real RequirePush integration or
cleanup. Never use a fixture receipt in production. Those changes and their
live qualification require separate operator approval.

## 3. Current producer/consumer map and migration order

All eight listed reusable workflow jobs currently checkout with fetch-depth 0. Existing publication uses the shared Invoke-ChatGptReportPush.ps1 helper or direct git pushes. Its caller-approved staged-blob behavior is not report-only. Existing request triggers and report producers remain unchanged until the approved cutover.

| Lane and exact current source | Current coupling | Required cutover contract |
| --- | --- | --- |
| chatgpt-exec.yml / reusable-chatgpt-exec.yml; Resolve-ChatGptExecRequest.ps1; write_chatgpt_progress_report.py; Write-ChatGptExecFinalReadback.ps1 | main and agent-ops request JSON pushes plus dispatch. Three progress publications, then required report publication with request removal. Harness writes summaries and may produce ignored artifact_readback trees. | First canary: trusted main dispatch with approved immutable request; run without publisher credential; four verified report-only transitions, sanitized direct data leaves, uploaded full-output artifact. Separate exact request consumption after required final readback. Preserve cleanup_request_after_run semantics. |
| chatgpt-apply-in.yml / reusable-chatgpt-apply-in.yml; chatgpt_apply_in tools | main payload/chunk pushes and dispatch. Heartbeats, applied/deleted source paths plus apply reports, work receipts and payload cleanup committed together; failure report path. | Bind complete chunk manifest and payload digest; retain hash and approved path checks. Source-changing apply produces a governed branch/PR, not direct main or report-ref write. Only typed data receipts and sanitized status go to report ref. No payload consumption until verified apply/PR disposition and required receipt; preserve commit_changes=false behavior. |
| chatgpt-stage-out.yml / reusable-chatgpt-stage-out.yml; chatgpt_stage_out/create_stage_out_bundle.py | main request push and dispatch; stage-out bundle, report and request cleanup in shared push. | Bind immutable source and approved paths; use a separate bounded bundle validator for .github/chatgpt_staging/out/<request_id>/, manifest, sizes and hashes. Verify staged output and report before consuming request. Preserve commit_outputs and artifact behavior. |
| manual-github-artifact-readback.yml / reusable-manual-github-artifact-readback.yml; parse_github_artifact_readback_request.py; resolve_github_artifact_readback_plan.py; stage_github_artifact_readback.py | main artifact-readback request push or explicit dispatch; downloads bounded artifact, stages out directory, report and request cleanup; required push. | Bind exact source run/artifact ID, verified source provenance, safe subpath/extraction and output manifest; treat artifact as untrusted data. Separate artifact permissions from report writes. Verify report and bounded output before cleanup; no execution of extracted content. |
| chatgpt-workflow-run-reporter.yml / reusable-chatgpt-workflow-run-reporter.yml; write_workflow_report.py; workflow_report_common.py; workflow_report_run.py | completed workflow_run or manual dispatch; required commit of completed-run report. | Trusted main reporter, fixed allowed workflow identities, completed run/attempt and event/source SHA. Read data only; never execute PR artifacts/source with write privileges. Completed-run scope under status_reports/repo-workflows remains distinct from live request polling. Prevent recursive publication loops. |
| chatgpt-staging-cleanup.yml / reusable-chatgpt-staging-cleanup.yml | main cleanup request or dispatch; selectable requests/payloads/out/reports; direct commit/push and failure report. | Separate cleanup plan scoped to authorized refs, exact manifests and request/claim disposition. Independent verify-before-delete and nonforced readback. No broad wildcard or maintained-source deletion. Publish cleanup report as data. |
| chatgpt-report-retention-cleanup.yml / reusable-chatgpt-report-retention-cleanup.yml; workflow_report_cleanup.py | scheduled/dispatch plan; deletes expired report, request and out paths and pushes directly. | Ref-aware immutable cleanup plan and explicit terminal/consumed proof. Preserve latest reports, claims, active/unknown runs, failure evidence, historical main. Revalidate exact candidate immediately before deletion; stop on conflicts. |
| ops-apply-patch.yml / reusable-ops-apply-patch.yml; .github/ops/tools/resolve_apply_patch_request.py | main and agent-ops triggers plus dispatch; source-changing patch lane, cleanup pushes to event request-source ref. | Preserve source branch/PR behavior and bind approved patch/base. Request cleanup uses only fixed authorized data ref with exact blob and consumption proof, never arbitrary event ref or main. |

The initial Exec direct-leaf validator is intentionally narrower than Stage-Out and artifact bundles, nested completed-run layouts and cleanup deletions. Do not broaden its whitelist indiscriminately. Create separate typed contracts and tests for each producer before migration.

Consumers include .github/scripts/Wait-ChatGptWorkflowReport.ps1, the operator-lane CHATGPT_EXEC_READBACK_CONTRACT.md, CHATGPT_HEARTBEAT_READBACK.md, CHATGPT_EXEC_LANE_OPERATOR_GUIDE.md, CHATGPT_STAGING_LANE_OPERATOR_GUIDE.md, CHATGPT_APPLY_IN_PAYLOAD_STAGING.md and workflow headers/body, source-ref/routing/validation records in Supabase, and connector-side file/readback calls. Explicitly bind ref, request ID, run/attempt, verified final marker and returned report commit. Preserve path layout where practical, concise summary files and full artifact readback. The operator guide still mentions a historical heartbeat/artifact-readback pointer that is absent from the current tree. Do not rely on that stale pointer; use the live Supabase routing and workflow source. Maintain Windows checkout safety: do not start committing Exec artifact_readback trees.

## 4. Retention and cutover

The current retention inputs are success 1 day, failure 7 days, cleanup 2 days, request 1 day and bundle 2 days; the planner also retains latest reports per workflow. These are existing policy defaults, not automatic permission to remove active work. A separate cleanup contract must preserve these defaults unless explicitly revised and must independently classify completed/consumed state and exact candidate identity. Unknown, running, ambiguous, or unverified final states must be retained. Preserve a minimal durable consumption/approval record so age-based cleanup cannot permit replay. Require exact expected request blob, report scope and bundle manifest; apply only against the verified current ref, replan if it advanced, and verify remote deletion. Dry run publishes no deletions. Retain historical source and Git history; no history rewriting.

Use a separately approved isolated canary before changing live routes. Start with one harmless Exec operation and no source mutation or credentials in output. Validate nonforced publication of all four phases and explicit final-marker readback, concurrent unrelated report advancement, rejected same-request modification, failure/timeout/cancellation, lost acknowledgement, stale/mismatched approved request and duplicate/rerun claim, exact consumption and cleanup, connector ref readback and artifact access. Run on native Windows and Linux; test real GitHub server permission/ref behavior. Never dual-write a protected main; rollback before protection means explicitly revert routing, not grant bypass. Keep immutable historical read paths for old requests.

## 5. Bounded next implementation tasks and gates

- [ ] **Authority and proposal contract, source-only:** Add failing real-Git tests for a trusted approval receipt that binds exact request blob, script bytes, source SHA, actor/dispatch and operation scope; define the atomic claim interface and prove same-ID/different-attempt rejection. Reuse existing candidate and transition validators. Do not infer consent from payload fields or implement a permissive fallback. Resolve the actual approved authority/claim mechanism before wiring to any live workflow.
- [ ] **Trusted Exec canary:** After specific workflow/credential/ref approval, update the Exec entry and reusable workflow, resolver, trusted publisher adapter, finalizer and consumer together. Keep the existing execution path until verified migration. Run all three standalone suites and new auth/claim/finalization tests in an explicitly authorized CI lane. Prove correct permissions, readback and cleanup against a separate protected test destination. No direct main report push or broad bypass.
- [ ] **Other producer/consumer slices:** Migrate one lane at a time using the map above; exercise typed data/bundle/deletion contracts, source PR path, retention and exact request cleanup. Update associated operator guidance and canonical Supabase routing with verified cutover evidence. Preserve existing operational semantics and avoid duplicate heavy CI. Verify all direct-main publication and request-source pushes reconciled before enforcement.
- [ ] **Exact-head gate and live enforcement:** Implement Slice 3 applicability-aware gate and hostile cases, then approved Slice 4 protected canary. Require exact tested head/tree, terminal applicable security and validation evidence; do not trust skipped/missing checks. Preserve independent review approvals, no broad bypass. Activate main protection only after separate authorization and verified canary.

This plan is a decision record and an implementation boundary, not a claim that the authority/claim mechanism, production publisher, cleanup, cutover or merge gate already works. The local pilot is verified; the next task must implement and validate the trusted request authority contract before live migration.

### Offline exact request consumption (Exec)

The fixture-only consumer `chatgpt_exec_production_consumption.py` requalifies the complete production and legacy wire contract, including exact artifact bytes and final readback; it does not trust a caller-supplied success marker. It reconstructs the approved request path, Git blob, content digest and immutable cleanup option from the approved proposal. It requires the separately observed fixture request route and tip to match the approved data repository/ref and request commit exactly. A moving or substituted request is rejected (including an unrelated ref advance; no optimistic retry).

Only verified success with `cleanup_request_after_run=true` may atomically remove the bound request leaf in the fixed in-memory store. Failure and disabled cleanup retain the request; incomplete or malformed evidence fails closed. It does not remove any claim, report, input, script, artifact or other request. The simulated generation and consumption digest are not Git commit IDs or live authorization. The retained journal prevents repeat consumption; uncertain acknowledgement is terminal and cannot be retried automatically. This is intentionally a one-request fixture store, not a persistent service or a crash-durable journal. Real GitHub ref readback, atomic compare-and-swap, durable replay/claim evidence, credentials, permissions and lost-ack reconciliation require separately approved live-canary design and verification. No existing workflow, cleanup path or routing is changed.
