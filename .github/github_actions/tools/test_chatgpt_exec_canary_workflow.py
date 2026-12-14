#!/usr/bin/env python3
"""Fail closed on drift of the isolated five-job canary workflow contract."""
from __future__ import annotations

import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from lib import workflow_modularization_contract_rules as contract_rules
from test_chatgpt_report_ci_wiring import UniqueLoader

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/manual-chatgpt-exec-claim-canary.yml"
JOBS = ("prepare", "claim", "execute", "prepare_publication", "finalize")
WRITERS = {"claim": "chatgpt-claim-canary", "finalize": "chatgpt-report-canary"}
SCRIPT = "python3 .github/scripts/validation/run_chatgpt_exec_canary_job.py"
ARTIFACTS = {
    "claim": (("seed","chatgpt-canary-progress-seed","seed_dir"),
              ("handoff","chatgpt-canary-claim-handoff","handoff_file")),
    "execute": (("result","chatgpt-canary-execution-result","result_dir"),),
    "prepare_publication": (("bundle","chatgpt-canary-publication-bundle","bundle_dir"),),
}


def expr(value):
    return "$" + "{{ " + value + " }}"


def step_out(step, field):
    return expr("steps."+step+".outputs."+field)


def expected_job_outputs(job):
    outputs = {}
    if job == "prepare":
        outputs["preparation"] = step_out("run", "preparation")
    elif job == "claim":
        for key in ("seed_receipt", "seed_receipt_sha256", "handoff_sha256"):
            outputs[key] = step_out("run", key)
    elif job == "prepare_publication":
        outputs["publication_sha256"] = step_out("run", "publication_sha256")
    for step, _, _ in ARTIFACTS.get(job, ()):
        outputs[step+"_id"] = expr("steps."+step+".outputs['artifact-id']")
        outputs[step+"_digest"] = expr("steps."+step+".outputs['artifact-digest']")
    return outputs


class WorkflowContractTests(unittest.TestCase):
    def assert_contract(self, data):
        self.assertEqual(set(data), {"name","on","permissions","concurrency","jobs"})
        self.assertEqual(data["name"], "11 Operator - ChatGPT Exec Claim Canary")
        self.assertEqual(set(data["on"]), {"workflow_dispatch"})
        inputs = data["on"]["workflow_dispatch"]
        self.assertEqual(set(inputs), {"inputs"})
        self.assertEqual(set(inputs["inputs"]), {"request_id","request_commit"})
        for value in inputs["inputs"].values():
            self.assertEqual(set(value), {"description","required","type"})
            self.assertEqual(value["required"], "true")
            self.assertEqual(value["type"], "string")
        self.assertEqual(data["permissions"], {"contents":"read","actions":"read"})
        self.assertEqual(data["concurrency"], {"group":"chatgpt-exec-claim-canary",
                                               "cancel-in-progress":"false"})
        self.assertEqual(tuple(data["jobs"]), JOBS)
        for index, name in enumerate(JOBS):
            job = data["jobs"][name]
            self.assertEqual(job["runs-on"],"ubuntu-24.04")
            self.assertEqual(job["timeout-minutes"],"15")
            allowed = {"runs-on","timeout-minutes","steps"}
            if index:
                allowed.add("needs")
                self.assertEqual(job["needs"],list(JOBS[:index]))
            if name in WRITERS:
                allowed.add("environment")
                self.assertEqual(job.get("environment"),WRITERS[name])
            outputs = expected_job_outputs(name)
            if outputs:
                allowed.add("outputs")
                self.assertEqual(job["outputs"],outputs)
            self.assertEqual(set(job),allowed)
            steps = job["steps"]
            self.assertEqual(len(steps), 3 + int(name in WRITERS) + len(ARTIFACTS.get(name,())))
            guard, checkout = steps[:2]
            # The guard is a hard failure, not a skipped job or always() bypass.
            self.assertEqual(guard, {"name":"Require trusted first attempt", "shell":"bash",
                "run":'''[[ "$GITHUB_REPOSITORY" == "malwaredevil/dcoir-collector" &&
   "$GITHUB_REPOSITORY_ID" == "1195607911" &&
   "$GITHUB_EVENT_NAME" == "workflow_dispatch" &&
   "$GITHUB_REF" == "refs/heads/main" &&
   "$GITHUB_RUN_ATTEMPT" == "1" &&
   "$RUNNER_ENVIRONMENT" == "github-hosted" &&
   "$RUNNER_OS" == "Linux" &&
   "$GITHUB_WORKFLOW_REF" == "malwaredevil/dcoir-collector/.github/workflows/manual-chatgpt-exec-claim-canary.yml@refs/heads/main" &&
   "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ &&
   "$GITHUB_WORKFLOW_SHA" =~ ^[0-9a-f]{40}$ ]]
'''})
            self.assertEqual(checkout, {"name":"Checkout exact source","uses":"actions/checkout@v7",
                "with":{"ref":expr("github.sha"),"persist-credentials":"false","fetch-depth":"1"}})
            pos=2
            if name in WRITERS:
                self.assertEqual(steps[pos], {
                    "name":"Mint scoped data token","id":"data_token",
                    "uses":"actions/create-github-app-token@v3.4.0",
                    "with":{"client-id":expr("vars.DCOIR_CANARY_APP_CLIENT_ID"),
                            "private-key":expr("secrets.DCOIR_CANARY_APP_PRIVATE_KEY"),
                            "owner":"malwaredevil","repositories":"dcoir-ops-data-canary",
                            "permission-contents":"write","skip-token-revoke":"false"}})
                pos+=1
            env={"GITHUB_TOKEN":expr("github.token"),"CANARY_NEEDS":expr("toJSON(needs)")}
            run=SCRIPT
            if name=="prepare":
                env.update(CANARY_DATA_REPOSITORY_ID=expr("vars.DCOIR_CANARY_DATA_REPOSITORY_ID"),
                           CANARY_REQUEST_ID=expr("inputs.request_id"),
                           CANARY_REQUEST_COMMIT=expr("inputs.request_commit"))
            if name in WRITERS:
                env.update(CANARY_DATA_TOKEN=step_out("data_token","token"),
                           CANARY_INSTALLATION_ID=step_out("data_token","installation-id"),
                           CANARY_EXPECTED_INSTALLATION_ID=expr("vars.DCOIR_CANARY_INSTALLATION_ID"))
                run='''[[ "$CANARY_INSTALLATION_ID" =~ ^[1-9][0-9]{0,19}$ &&
   "$CANARY_INSTALLATION_ID" == "$CANARY_EXPECTED_INSTALLATION_ID" ]]
'''+SCRIPT+"\n"
            self.assertEqual(steps[pos],{"name":"Run fixed canary phase","id":"run","shell":"bash",
                                         "env":env,"run":run})
            for step,(identity,artifact,path) in zip(steps[pos+1:],ARTIFACTS.get(name,())):
                self.assertEqual(step,{"name":"Upload "+artifact,"id":identity,
                    "uses":"actions/upload-artifact@v7",
                    "with":{"name":artifact,"path":step_out("run",path),
                            "if-no-files-found":"error","archive":"true",
                            "overwrite":"false","include-hidden-files":"false",
                            "retention-days":"7"}})

    def workflow(self):
        self.assertTrue(WORKFLOW.is_file(),"Manual five-job canary workflow is missing")
        return yaml.load(WORKFLOW.read_text(encoding="utf-8"),Loader=UniqueLoader)

    def test_exact_five_job_contract(self):
        self.assert_contract(self.workflow())

    def test_hostile_workflow_mutations_are_rejected(self):
        original=self.workflow()
        for change in (
            lambda x:x["on"].update(push={}),
            lambda x:x["permissions"].update(contents="write"),
            lambda x:x["concurrency"].update({"cancel-in-progress":"true"}),
            lambda x:x["jobs"]["claim"].pop("environment"),
            lambda x:x["jobs"]["execute"].update(environment="chatgpt-claim-canary"),
            lambda x:x["jobs"]["finalize"].update(environment="chatgpt-claim-canary"),
            lambda x:x["jobs"]["finalize"].update(needs=["prepare_publication"]),
            lambda x:x["jobs"]["claim"].update({"continue-on-error":"true"}),
            lambda x:x["jobs"]["claim"]["steps"][0].update(run="true"),
            lambda x:x["jobs"]["claim"]["steps"][1]["with"].update({"persist-credentials":"true"}),
            lambda x:x["jobs"]["claim"]["steps"][2]["with"].pop("repositories"),
            lambda x:x["jobs"]["claim"]["steps"][2]["with"].update({"skip-token-revoke":"true"}),
            lambda x:x["jobs"]["execute"]["steps"][2]["env"].update(CANARY_DATA_TOKEN="token"),
            lambda x:x["jobs"]["prepare"]["steps"][2]["env"].update(CANARY_REQUEST_COMMIT="wrong"),
            lambda x:x["jobs"]["claim"]["steps"][3].update(run=SCRIPT),
            lambda x:x["jobs"]["claim"]["outputs"].update(handoff_digest=step_out("seed","artifact-digest")),
            lambda x:x["jobs"]["claim"]["outputs"].update(handoff_digest=step_out("handoff","artifact-digest")),
            lambda x:x["jobs"]["claim"]["steps"][4]["with"].update(overwrite="true"),
            lambda x:x["jobs"]["prepare_publication"]["steps"][3]["with"].update(archive="false"),
            lambda x:x["jobs"]["finalize"]["steps"].append({"run":"echo bypass"}),
        ):
            changed=copy.deepcopy(original)
            change(changed)
            with self.assertRaises(AssertionError):
                self.assert_contract(changed)

    def test_unapproved_token_action_is_rejected_for_each_writer(self):
        original = self.workflow()
        self.assert_contract(original)
        for job in WRITERS:
            for action in (
                "actions/create-github-app-token@v3.3.0",
                "actions/create-github-app-token@v3",
                "actions/create-github-app-token@v3.4.1",
                "actions/create-github-app-token@main",
                "untrusted/create-github-app-token@v3.4.0",
            ):
                with self.subTest(job=job, action=action):
                    changed = copy.deepcopy(original)
                    changed["jobs"][job]["steps"][2]["uses"] = action
                    with self.assertRaises(AssertionError):
                        self.assert_contract(changed)

    def test_duplicate_yaml_keys_fail_closed(self):
        with self.assertRaises(yaml.YAMLError):
            yaml.load("jobs: {}\njobs: {}\n",Loader=UniqueLoader)

    def test_isolated_canary_is_excluded_from_main_branch_reporter(self):
        reporter = ROOT / ".github/workflows/chatgpt-workflow-run-reporter.yml"
        data = yaml.load(reporter.read_text(encoding="utf-8"), Loader=UniqueLoader)
        allowlist = data["on"]["workflow_run"]["workflows"]
        self.assertNotIn(self.workflow()["name"], allowlist)
        self.assertIn("11 Operator - ChatGPT Exec", allowlist)

        contracts = {"workflow_contracts": [
            {"file": str(WORKFLOW.relative_to(ROOT)), "migration_status": "active"},
            {"file": ".github/workflows/chatgpt-exec.yml", "migration_status": "active"},
        ]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "reporter.yml"
            path.write_text("workflows:\n  - 11 Operator - ChatGPT Exec Claim Canary\n",
                            encoding="utf-8")
            findings = []
            with patch.object(contract_rules, "REPORTER_PATH", path):
                contract_rules.check_reporter_allowlist(findings, contracts)
            self.assertTrue(any("isolated canary" in finding for finding in findings))
            self.assertTrue(any("reporter allowlist missing" in finding for finding in findings))


if __name__=="__main__":
    unittest.main(verbosity=2)
