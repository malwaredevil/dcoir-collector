#!/usr/bin/env python3
"""Runner boundary tests for the five-job canary workflow."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_chatgpt_exec_canary_artifacts as artifacts
import test_chatgpt_exec_canary_archive as archives
import test_chatgpt_exec_canary_contents as contents
import test_chatgpt_exec_canary_policy as policies
from test_canary_destination_protection import DestinationMock as D
from validate_chatgpt_exec_canary_archive import read_verified_archive
from validate_chatgpt_exec_github_claim import ContractError, approval_digest, canonical

SEED, HANDOFF, RESULT, BUNDLE = artifacts.NAMES
ROOT = Path(__file__).resolve().parents[3]
TOKEN = "synthetic-source-token"


def env_for(context):
    return {"GITHUB_"+key.upper():str(value) for key,value in context.items()
            if key != "checkout_sha"}


def prior(preparation, receipt, handoff_digest):
    return {
        "prepare":{"result":"success","outputs":{"preparation":canonical(preparation).decode()}},
        "claim":{"result":"success","outputs":{
            "seed_receipt":canonical(receipt).decode(),
            "seed_receipt_sha256":hashlib.sha256(canonical(receipt)).hexdigest(),
            "handoff_sha256":handoff_digest,
            "seed_id":"7000","seed_digest":"1"*64,
            "handoff_id":"7001","handoff_digest":"2"*64}},
    }


def source_for(m):
    def source(method, path, body=None):
        if path == policies.MAIN_BRANCH:
            return 200, policies.main_branch(m.policy["source_sha"])
        if path in (policies.CLAIM_ENV, policies.REPORT_ENV):
            return 200, policies.environment(
                m.policy["environment_id"] if path == policies.CLAIM_ENV else 322,
                path.rsplit("/", 1)[1], m.policy["reviewer_id"])
        if path.endswith("/actions/workflows/manual-chatgpt-exec-claim-canary.yml"):
            return 200, {"id":m.policy["workflow_id"], "path":m.policy["workflow_path"], "state":"active"}
        return m.source_api(method, path, body)
    return source


class RunnerTests(unittest.TestCase):
    def module(self):
        try:
            import run_chatgpt_exec_canary_job as mod
        except ModuleNotFoundError as exc:
            if exc.name != "run_chatgpt_exec_canary_job":
                raise
            self.fail("Trusted workflow runner adapter is not implemented")
        return mod

    def test_context_uses_real_checkout_and_strict_numeric_fields(self):
        m = policies.PolicyMock()
        mod = self.module()
        env = env_for(m.context)
        self.assertEqual(mod.actual_context(env,m.source_sha),m.context)
        self.assertEqual(mod.actual_context(env,"0"*40)["checkout_sha"],"0"*40)
        for key in ("GITHUB_REPOSITORY_ID","GITHUB_ACTOR_ID","GITHUB_RUN_ID","GITHUB_RUN_ATTEMPT"):
            for value in ("0","01","-1","1.0","true","1\n2"):
                with self.subTest(key=key,value=value), self.assertRaises(ContractError):
                    mod.actual_context(dict(env,**{key:value}),m.source_sha)

    def test_prepare_uses_read_only_source_and_emits_exact_approval(self):
        mod = self.module()
        m = artifacts.MockArtifacts("prepare")
        for key in ("actor","triggering_actor"):
            m.run[key]["type"]="User"
        source = source_for(m)
        env = {"CANARY_DATA_REPOSITORY_ID":str(m.policy["data_repository_id"]),
               "CANARY_REQUEST_ID":m.request["request_id"],
               "CANARY_REQUEST_COMMIT":m.request["request_commit"]}
        with tempfile.TemporaryDirectory() as temp:
            out,summary = mod.run_phase(context=m.context,env=env,root=ROOT,
                scratch=Path(temp),source_api=source,source_token=TOKEN)
        prepared = json.loads(out["preparation"])
        self.assertEqual(prepared["policy"],m.policy)
        self.assertEqual(prepared["request"],m.request)
        self.assertEqual(prepared["report_environment_id"],322)
        digest=approval_digest(m.policy,m.request)
        self.assertEqual(prepared["claim_sha256"],digest)
        self.assertIn("approve-chatgpt-exec sha256:"+digest,summary)
        self.assertEqual(m.claim_posts,0)

    def test_exact_needs_outputs_are_required_and_digests_are_bound(self):
        mod = self.module()
        f = contents.ContentTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        m=f.m
        prep={"policy":m.policy,"request":m.request,"report_environment_id":322,
              "claim_sha256":approval_digest(m.policy,m.request)}
        needs=prior(prep,{"seed":"receipt"},f.digest)
        got=mod.read_needs("execute",canonical(needs).decode())
        self.assertEqual(got["prepare"]["preparation"],canonical(prep).decode())
        for mutate in (
            lambda v:v.pop("prepare"),
            lambda v:v.update(extra={"result":"success","outputs":{}}),
            lambda v:v["claim"].update(result="skipped"),
            lambda v:v["claim"]["outputs"].update(handoff_id="7000"),
            lambda v:v["claim"]["outputs"].update(seed_id="07000"),
            lambda v:v["claim"]["outputs"].update(seed_digest="sha256:"+"1"*64),
            lambda v:v["claim"]["outputs"].update(seed_receipt_sha256="0"*64),
            lambda v:v["claim"]["outputs"].update(token="unexpected"),
        ):
            bad=copy.deepcopy(needs)
            mutate(bad)
            with self.assertRaises(ContractError):
                mod.read_needs("execute",canonical(bad).decode())
        with self.assertRaises(ContractError):
            mod.read_needs("execute",'{"prepare":{},"prepare":{}}')

    def test_read_only_jobs_reject_writer_credentials_and_protected_jobs_require_separate_token(self):
        mod=self.module()
        for phase in ("prepare","execute","prepare_publication"):
            for key in ("CANARY_DATA_TOKEN","DCOIR_CANARY_APP_PRIVATE_KEY"):
                with self.subTest(phase=phase,key=key),self.assertRaises(ContractError):
                    mod.check_credentials(phase,{key:""},TOKEN)
        for phase in ("claim","finalize"):
            for env in ({},{"CANARY_DATA_TOKEN":TOKEN},
                        {"CANARY_DATA_TOKEN":"data","DCOIR_CANARY_APP_PRIVATE_KEY":""}):
                with self.assertRaises(ContractError):
                    mod.check_credentials(phase,env,TOKEN)
            mod.check_credentials(phase,{"CANARY_DATA_TOKEN":"different"},TOKEN)

    def test_execute_acquires_exact_verified_handoff_before_fixed_sentinel(self):
        mod=self.module()
        f=contents.ContentTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        m=f.m
        final=artifacts.MockArtifacts("execute")
        m.jobs,m.context,m.artifacts,m.expected=final.jobs,final.context,final.artifacts,final.expected
        for key in ("actor","triggering_actor"):
            m.run[key]["type"]="User"
        prep={"policy":m.policy,"request":m.request,"report_environment_id":322,
              "claim_sha256":approval_digest(m.policy,m.request)}
        needs=prior(prep,{"seed":"receipt"},f.digest)
        raw=archives.make_zip(f.contents[HANDOFF].items())
        digest=hashlib.sha256(raw).hexdigest()
        needs["claim"]["outputs"]["handoff_digest"]=digest
        m.expected[HANDOFF]["digest"]=digest
        m.artifacts[1].update(size_in_bytes=len(raw),digest="sha256:"+digest)
        source = source_for(m)
        def download(metadata,request_id,token):
            self.assertEqual(metadata["id"],7001)
            self.assertEqual(token,TOKEN)
            return read_verified_archive(metadata,request_id,raw)
        with tempfile.TemporaryDirectory() as temp,patch.object(mod,"download_verified_archive",side_effect=download):
            env={"CANARY_NEEDS":canonical(needs).decode()}
            out,_=mod.run_phase(context=m.context,env=env,root=ROOT,scratch=Path(temp),
                source_api=source,source_token=TOKEN,now=artifacts.NOW)
            result=json.loads((Path(out["result_dir"])/"execution_result.json").read_bytes())
            self.assertEqual(result["result"],"success")
            self.assertEqual(result["claim_handoff_sha256"],f.digest)
            self.assertEqual(result["job_binding"]["phase"],"execute")
        with tempfile.TemporaryDirectory() as temp,patch.object(mod,"download_verified_archive",side_effect=download):
            needs["claim"]["outputs"]["handoff_sha256"]="0"*64
            with self.assertRaises(ContractError):
                mod.run_phase(context=m.context,env={"CANARY_NEEDS":canonical(needs).decode()},
                    root=ROOT,scratch=Path(temp),source_api=source,source_token=TOKEN,now=artifacts.NOW)
            self.assertEqual(list(Path(temp).iterdir()),[])
        self.assertEqual(m.claim_posts,1)

    def test_protected_claim_adapter_creates_only_one_claim_and_exact_seed(self):
        import os
        import test_chatgpt_report_network as network
        from canary_report_git_transport import CanaryReportGit, LOCAL_CONFIG_ENV
        from test_chatgpt_report_transition import TransitionTests
        mod=self.module()
        g=TransitionTests()
        g.setUp()
        self.addCleanup(g.doCleanups)
        m=artifacts.MockArtifacts("claim")
        for key in ("actor","triggering_actor"):
            m.run[key]["type"]="User"
        source = source_for(m)
        prep={"policy":m.policy,"request":m.request,"report_environment_id":322,
              "claim_sha256":approval_digest(m.policy,m.request)}
        needs={"prepare":{"result":"success","outputs":{"preparation":canonical(prep).decode()}}}
        env={"CANARY_NEEDS":canonical(needs).decode(),"CANARY_DATA_TOKEN":"synthetic-data"}
        with patch.dict(os.environ,LOCAL_CONFIG_ENV), \
                CanaryReportGit(m.policy["data_repository_id"],"synthetic-data",root=g.root) as t, \
                tempfile.TemporaryDirectory() as temp:
            local=network.LocalTransport(t.repo,g.remote)
            t.fetch_tip,t.tip,t.push=local.fetch_tip,local.tip,local.push
            out,_=mod.run_phase(context=m.context,env=env,root=ROOT,scratch=Path(temp),
                source_api=source,source_token=TOKEN,data_api=D(m.data_api),transport=t)
            receipt=json.loads(out["seed_receipt"])
            self.assertEqual(len(receipt["phase_receipts"]),2)
            self.assertEqual(len(local.pushes),2)
            self.assertEqual(m.claim_posts,1)
            handoff=Path(out["handoff_file"]).read_bytes()
            self.assertEqual(hashlib.sha256(handoff[:-1]).hexdigest(),out["handoff_sha256"])
            self.assertEqual(hashlib.sha256(canonical(receipt)).hexdigest(),out["seed_receipt_sha256"])
            self.assertEqual(len([p for p in Path(out["seed_dir"]).rglob("*") if p.is_file()]),3)
            with tempfile.TemporaryDirectory() as second:
                with self.assertRaises(ContractError):
                    mod.run_phase(context=m.context,env=env,root=ROOT,scratch=Path(second),
                        source_api=source,source_token=TOKEN,data_api=D(m.data_api),transport=t)
            self.assertEqual(m.claim_posts,1)

    def test_publication_adapters_consume_exact_protected_job_outputs(self):
        import test_chatgpt_exec_canary_prepare_publication as preparing
        import test_chatgpt_exec_canary_finalize as finalizing
        mod=self.module()
        for phase,fixture_class in (("prepare_publication",preparing.PreparationTests),
                                    ("finalize",finalizing.FinalizeTests)):
            f=fixture_class()
            f.setUp()
            self.addCleanup(f.doCleanups)
            m=f.m
            prep={"policy":m.policy,"request":m.request,"report_environment_id":322,
                  "claim_sha256":approval_digest(m.policy,m.request)}
            needs=prior(prep,f.receipt,f.f.digest)
            for name,prefix in ((SEED,"seed"),(HANDOFF,"handoff")):
                needs["claim"]["outputs"].update({prefix+"_id":str(m.expected[name]["id"]),
                                                  prefix+"_digest":m.expected[name]["digest"]})
            needs["execute"]={"result":"success","outputs":{
                "result_id":str(m.expected[RESULT]["id"]),"result_digest":m.expected[RESULT]["digest"]}}
            source=f.source if phase=="prepare_publication" else f.a.source
            env={"CANARY_NEEDS":canonical(needs).decode()}
            extra={}
            if phase=="finalize":
                needs["prepare_publication"]={"result":"success","outputs":{
                    "publication_sha256":f.digest,"bundle_id":str(m.expected[BUNDLE]["id"]),
                    "bundle_digest":m.expected[BUNDLE]["digest"]}}
                env={"CANARY_NEEDS":canonical(needs).decode(),"CANARY_DATA_TOKEN":"synthetic-data"}
                extra={"data_api":D(f.data),"transport":f.transport}
            def download(metadata,request_id,token):
                self.assertEqual(token,TOKEN)
                return read_verified_archive(metadata,request_id,f.archives[metadata["name"]])
            with self.subTest(phase=phase),tempfile.TemporaryDirectory() as temp, \
                    patch.object(mod,"download_verified_archive",side_effect=download), \
                    patch("prepare_chatgpt_exec_canary_publication.download_verified_archive",side_effect=download), \
                    patch("finalize_chatgpt_exec_canary_publication.download_verified_archive",side_effect=download):
                out,summary=mod.run_phase(context=m.context,env=env,root=ROOT,scratch=Path(temp),
                    source_api=source,source_token=TOKEN,now=artifacts.NOW,**extra)
                if phase=="prepare_publication":
                    manifest=json.loads((Path(out["bundle_dir"])/"publication_manifest.json").read_bytes())
                    self.assertIn("approve-chatgpt-report sha256:"+manifest["publication_sha256"],summary)
                    self.assertEqual(out["publication_sha256"],manifest["publication_sha256"])
                else:
                    self.assertEqual(out["publication_status"],"verified")
                    self.assertEqual(out["sentinel_result"],"success")
                    self.assertEqual(len(f.local.pushes),2)
                    self.assertEqual(out["remote_head_sha"],f.local.tip())

    def test_output_line_injection_is_rejected_before_any_write(self):
        mod=self.module()
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"outputs"
            path.touch()
            with self.assertRaises(ContractError):
                mod.emit_outputs(path,{"good":"ok","bad":"line\ninjected=1"})
            self.assertEqual(path.read_bytes(),b"")
            mod.emit_outputs(path,{"preparation":'{"request_id":"sample"}'})
            self.assertEqual(path.read_bytes(),b'preparation={"request_id":"sample"}\n')


if __name__=="__main__":
    unittest.main(verbosity=2)
