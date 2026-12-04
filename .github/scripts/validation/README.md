# Shared repository validation tools

These tools are maintained independently of the retired PR reviewer.

- `validate-codex-local.sh`: bounded local repository validation.
- `validate-codeql-security-workflow.py`: CodeQL workflow shape checks.
- `validate-windows-powershell-51.ps1`: Windows PowerShell parser checks; the existing Windows workflow remains the evidence of record.
- `read-pr-validation-state.py`: exact-head PR validation and review readback; see its sibling selftest.
- `test-collector-fullregression-mission-readiness.ps1`: FullRegression evidence gate.
- `audit_generated_evidence.py`: generated-evidence retention audit; see its sibling unit tests.

Run the tools from the repository root unless their documented arguments select another root.
