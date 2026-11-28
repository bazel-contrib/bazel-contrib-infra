"""Exercise apply ordering and refusal paths without infrastructure or credentials."""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import auto_apply

SHA = "a" * 40
HEAD = "b" * 40


class AutoApplyTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        previous = Path.cwd()
        os.chdir(self.directory.name)
        self.addCleanup(os.chdir, previous)
        Path("event.json").write_text(
            json.dumps(
                {
                    "repository": {
                        "default_branch": "main",
                        "full_name": auto_apply.REPOSITORY,
                    },
                }
            )
        )
        self.env = {
            "GITHUB_ACTIONS": "true",
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REPOSITORY": auto_apply.REPOSITORY,
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": SHA,
            "GITHUB_EVENT_PATH": "event.json",
            "BUILDKITE_API_TOKEN": "test-only",
        }
        self.pr = {
            "number": 5,
            "merged_at": "2026-11-28T00:00:00Z",
            "merge_commit_sha": SHA,
            "base": {"ref": "main", "repo": {"full_name": auto_apply.REPOSITORY}},
            "head": {"sha": HEAD},
            "user": {"login": "author"},
        }
        self.reviews = [
            {
                "user": {"login": "reviewer", "type": "User"},
                "state": "APPROVED",
                "commit_id": HEAD,
            }
        ]
        self.backend = {"backend": {"type": "s3", "config": {"use_lockfile": True}}}
        self.snapshot = {
            "version": 4,
            "lineage": "test-lineage",
            "serial": 3,
            "resources": [
                {
                    "mode": "managed",
                    "type": "buildkite_organization",
                    "name": "settings",
                    "instances": [{}],
                },
                {
                    "mode": "managed",
                    "type": "buildkite_pipeline",
                    "name": "pipelines",
                    "instances": [
                        {"index_key": "rules-lint"},
                        {"index_key": "tar-bzl"},
                    ],
                },
            ],
        }
        self.plan = {
            "prior_state": {
                "values": {
                    "root_module": {
                        "resources": [
                            {
                                "mode": "managed",
                                "address": "buildkite_organization.settings",
                            },
                            {
                                "mode": "managed",
                                "address": 'buildkite_pipeline.pipelines["rules-lint"]',
                            },
                            {
                                "mode": "managed",
                                "address": 'buildkite_pipeline.pipelines["tar-bzl"]',
                            },
                        ]
                    }
                }
            },
            "resource_changes": [{"change": {"actions": ["create"]}}],
            "planned_values": {
                "root_module": {
                    "resources": [
                        {
                            "type": "buildkite_pipeline",
                            "values": {
                                "steps": ".buildkite/pipeline.py | buildkite-agent pipeline upload",
                                "repository": "https://github.com/bazel-contrib/rules_python.git",
                                "default_branch": "main",
                            },
                        }
                    ]
                }
            },
        }
        self.tree = {
            "tree": [
                {"path": ".buildkite/pipeline.py", "type": "blob", "mode": "100755"}
            ]
        }
        self.refs = [SHA, SHA]
        self.commands = []
        self.messages = []
        self.failure = ""
        self.checkout = SHA
        self.protected = True

    def fake_run(self, args, **kwargs):
        self.commands.append(args)
        if args[:2] == ["git", "rev-parse"]:
            return self.checkout
        if args[:2] == ["gh", "api"]:
            return json.dumps([self.reviews])
        phase = args[1]
        if phase == self.failure:
            raise auto_apply.Refusal(
                f"tofu {phase} failed (exit 1); private output withheld"
            )
        if phase == "init":
            data = Path(kwargs["env"]["TF_DATA_DIR"])
            data.mkdir()
            (data / "terraform.tfstate").write_text(json.dumps(self.backend))
        if phase == "show":
            return json.dumps(self.plan)
        if phase == "state":
            self.assertEqual(args, ["tofu", "state", "pull"])
            return json.dumps(self.snapshot)
        return ""

    def fake_github(self, path):
        if "/branches/" in path:
            return {"protected": self.protected}
        if "/commits/" in path:
            return [self.pr]
        if "/git/ref/" in path:
            return {"object": {"sha": self.refs.pop(0)}}
        if "/git/trees/" in path:
            self.assertIn("repos/bazel-contrib/rules_python/", path)
            return self.tree
        self.fail("Unexpected GitHub API path")

    def execute(self):
        with (
            patch.object(auto_apply, "run", side_effect=self.fake_run),
            patch.object(auto_apply, "github", side_effect=self.fake_github),
            patch.object(auto_apply, "summary", side_effect=self.messages.append),
        ):
            auto_apply.apply(self.env)

    def phases(self):
        return [command[1] for command in self.commands if command[0] == "tofu"]

    def test_applies_only_saved_locked_plan_after_all_gates(self):
        self.execute()
        self.assertEqual(
            self.phases(), ["init", "validate", "state", "plan", "show", "apply"]
        )
        plan = next(c for c in self.commands if c[:2] == ["tofu", "plan"])
        apply = next(c for c in self.commands if c[:2] == ["tofu", "apply"])
        self.assertIn("-lockfile=readonly", self.commands[2])
        self.assertIn("-lock=true", plan)
        self.assertIn("-lock=true", apply)
        self.assertIn("-lock-timeout=5m", plan)
        self.assertIn("-lock-timeout=5m", apply)
        self.assertEqual(
            apply[-1],
            next(a.removeprefix("-out=") for a in plan if a.startswith("-out=")),
        )
        self.assertIn(f"Applied reviewed merged revision {SHA}", self.messages)
        self.assertFalse(
            any("migrate" in a or "-lock=false" in a for c in self.commands for a in c)
        )

    def test_refuses_pr_fork_manual_and_mismatched_checkout(self):
        for key, value in [
            ("GITHUB_EVENT_NAME", "pull_request"),
            ("GITHUB_EVENT_NAME", "workflow_dispatch"),
            ("GITHUB_REPOSITORY", "fork/infra"),
            ("GITHUB_REF", "refs/heads/feature"),
            ("GITHUB_ACTIONS", "false"),
        ]:
            with self.subTest(key=key, value=value), patch.dict(self.env, {key: value}):
                with self.assertRaises(auto_apply.Refusal):
                    self.execute()
        self.checkout = HEAD
        with self.assertRaisesRegex(auto_apply.Refusal, "Checkout"):
            self.execute()
        self.assertEqual(self.phases(), [])

    def test_refuses_unapproved_or_direct_push(self):
        self.pr["merged_at"] = None
        with self.assertRaisesRegex(auto_apply.Refusal, "merge of one"):
            self.execute()
        self.pr["merged_at"] = "2026-11-28"
        self.reviews[0]["commit_id"] = "c" * 40
        with self.assertRaisesRegex(auto_apply.Refusal, "human approval"):
            self.execute()
        self.reviews[0]["state"] = "CHANGES_REQUESTED"
        with self.assertRaisesRegex(auto_apply.Refusal, "change request"):
            self.execute()
        self.assertEqual(self.phases(), [])

    def test_unprotected_branch_never_initializes(self):
        self.protected = False
        with self.assertRaisesRegex(auto_apply.Refusal, "Protected default branch"):
            self.execute()
        self.assertEqual(self.phases(), [])

    def test_private_command_output_not_in_failure(self):
        with self.assertRaises(auto_apply.Refusal) as failure:
            auto_apply.run(
                [
                    sys.executable,
                    "-c",
                    "import sys; print('private-provider-output'); sys.exit(3)",
                ]
            )
        self.assertNotIn("private-provider-output", str(failure.exception))
        self.assertIn("exit 3", str(failure.exception))

    def test_latest_human_vote_and_bot_approval(self):
        self.reviews.append(dict(copy.deepcopy(self.reviews[0]), state="DISMISSED"))
        with self.assertRaisesRegex(auto_apply.Refusal, "human approval"):
            self.execute()
        self.reviews = [self.reviews[0]]
        self.reviews[0]["user"]["type"] = "Bot"
        with self.assertRaisesRegex(auto_apply.Refusal, "human approval"):
            self.execute()

    def test_superseded_before_plan(self):
        self.refs = [HEAD]
        self.execute()
        self.assertEqual(self.phases(), [])
        self.assertIn("Skipped superseded revision; no apply", self.messages)

    def test_superseded_after_plan(self):
        self.refs = [SHA, HEAD]
        self.execute()
        self.assertNotIn("apply", self.phases())

    def test_newer_docs_merge_can_apply_cumulative_configuration(self):
        # The workflow schedules every main push, including docs-only merge B
        # that superseded an earlier infrastructure merge A.
        self.env["GITHUB_SHA"] = HEAD
        self.checkout = HEAD
        self.pr["merge_commit_sha"] = HEAD
        self.refs = [HEAD, HEAD]
        self.execute()
        self.assertIn("apply", self.phases())
        self.assertIn(f"Applied reviewed merged revision {HEAD}", self.messages)

    def test_import_populated_plan_cannot_fake_persisted_state(self):
        # Even though plan.prior_state includes all required managed identities,
        # an actually empty original backend must abort before invoking plan.
        self.snapshot["resources"] = []
        with self.assertRaisesRegex(auto_apply.Refusal, "Original backend snapshot"):
            self.execute()
        self.assertEqual(self.phases(), ["init", "validate", "state"])

    def test_unmigrated_backend_snapshot_rejected(self):
        for snapshot in (
            {},
            {"lineage": "test-lineage", "serial": 0},
            {
                "lineage": "test-lineage",
                "serial": 1,
                "resources": [
                    {
                        "mode": "data",
                        "type": "buildkite_team",
                        "name": "everyone",
                        "instances": [{}],
                    }
                ],
            },
        ):
            with self.subTest(snapshot=snapshot), self.assertRaises(auto_apply.Refusal):
                auto_apply.persisted_state(snapshot)

    def test_missing_credentials(self):
        del self.env["BUILDKITE_API_TOKEN"]
        with self.assertRaisesRegex(auto_apply.Refusal, "credential missing"):
            self.execute()
        self.assertEqual(self.phases(), [])

    def test_backend_locking_and_local_refusal(self):
        for backend in [
            {},
            {"backend": {"type": "local"}},
            {"backend": {"type": "s3", "config": {}}},
            {"backend": {"type": "http"}},
        ]:
            with self.subTest(backend=backend), self.assertRaises(auto_apply.Refusal):
                auto_apply.locked_backend(backend)
        for backend in [
            {"type": "s3", "config": {"use_lockfile": True}},
            {"type": "s3", "config": {"dynamodb_table": "test-only"}},
            {"type": "gcs"},
            {"type": "azurerm"},
        ]:
            auto_apply.locked_backend({"backend": backend})
        self.backend = {"backend": {"type": "local"}}
        with self.assertRaises(auto_apply.Refusal):
            self.execute()
        self.assertEqual(self.phases(), ["init"])

    def test_empty_old_or_destructive_state_never_applies(self):
        for change in (
            "empty",
            "old",
            "delete",
            "replace",
            "forget",
            "move",
            "data-only",
            "wrong-state",
        ):
            plan = copy.deepcopy(self.plan)
            if change == "empty":
                plan["prior_state"] = {}
            elif change == "old":
                plan["prior_state"]["values"]["root_module"]["resources"][0][
                    "address"
                ] = "buildkite_pipeline.rules_lint"
            elif change == "move":
                plan["resource_changes"][0]["previous_address"] = "old.address"
            elif change == "forget":
                plan["resource_changes"][0]["change"]["actions"] = ["forget"]
            elif change in {"data-only", "wrong-state"}:
                plan["prior_state"]["values"]["root_module"]["resources"] = [
                    {
                        "mode": "data" if change == "data-only" else "managed",
                        "address": "unrelated.resource",
                    }
                ]
            else:
                plan["resource_changes"][0]["change"]["actions"] = (
                    ["delete", "create"] if change == "replace" else ["delete"]
                )
            with self.subTest(change=change), self.assertRaises(auto_apply.Refusal):
                auto_apply.safe_plan(plan)

    def test_generator_absent_not_executable_or_truncated(self):
        for tree in (
            {"tree": []},
            {
                "tree": [
                    {"path": ".buildkite/pipeline.py", "type": "blob", "mode": "100644"}
                ]
            },
            {"tree": [], "truncated": True},
        ):
            self.tree = tree
            with (
                self.subTest(tree=tree),
                patch.object(auto_apply, "github", side_effect=self.fake_github),
            ):
                with self.assertRaises(auto_apply.Refusal):
                    auto_apply.generator_prerequisites(self.plan)

    def test_init_validate_plan_and_apply_fail_closed(self):
        for phase in ("init", "validate", "state", "plan", "apply"):
            with self.subTest(phase=phase):
                self.failure = phase
                self.refs = [SHA, SHA]
                self.commands = []
                self.messages = []
                metadata = Path(".terraform/terraform.tfstate")
                if metadata.exists():
                    metadata.unlink()
                    metadata.parent.rmdir()
                with self.assertRaisesRegex(auto_apply.Refusal, f"tofu {phase} failed"):
                    self.execute()
                self.assertEqual(self.phases()[-1], phase)
                self.assertFalse(any(m.startswith("Applied ") for m in self.messages))


if __name__ == "__main__":
    unittest.main()
