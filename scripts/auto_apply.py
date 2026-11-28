#!/usr/bin/env python3
"""Apply a reviewed merged revision from GitHub Actions only.

Usage: python3 scripts/auto_apply.py

Requires an approved shared backend committed by its owner and an existing
migrated state. Never migrates state, disables locking, or prints private plans.
"""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

REPOSITORY = "bazel-contrib/bazel-contrib-infra"
EXISTING_MANAGED_ADDRESSES = {
    "buildkite_organization.settings",
    'buildkite_pipeline.pipelines["rules-lint"]',
    'buildkite_pipeline.pipelines["tar-bzl"]',
}


class Refusal(Exception):
    """An apply prerequisite failed; no bypass is provided."""


def run(args, *, stdout=subprocess.PIPE, env=None):
    result = subprocess.run(
        args, stdout=stdout, stderr=subprocess.PIPE, text=True, env=env
    )
    if result.returncode:
        # Provider output can contain private state. Report only the phase/status.
        raise Refusal(
            f"{args[0]} {args[1]} failed (exit {result.returncode}); private output withheld"
        )
    return result.stdout


def github(path):
    return json.loads(run(["gh", "api", path]))


def summary(message):
    print(message)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as output:
            output.write(message + "\n")


def trusted_revision(env):
    if (
        env.get("GITHUB_ACTIONS") != "true"
        or env.get("GITHUB_EVENT_NAME") != "push"
        or env.get("GITHUB_REPOSITORY") != REPOSITORY
    ):
        raise Refusal("Only this repository's default-branch push workflow may apply")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())
    branch = event["repository"]["default_branch"]
    sha = env["GITHUB_SHA"]
    if (
        event["repository"]["full_name"] != REPOSITORY
        or env.get("GITHUB_REF") != f"refs/heads/{branch}"
        or not re.fullmatch(r"[0-9a-f]{40}", sha)
        or event.get("deleted")
    ):
        raise Refusal("Expected a valid default-branch revision")
    if run(["git", "rev-parse", "HEAD"]).strip() != sha:
        raise Refusal("Checkout does not match the triggering revision")
    if not github(f"repos/{REPOSITORY}/branches/{branch}")["protected"]:
        raise Refusal("Protected default branch required before activation")
    pulls = github(f"repos/{REPOSITORY}/commits/{sha}/pulls?per_page=100")
    merged = [
        pr
        for pr in pulls
        if pr["merged_at"]
        and pr["merge_commit_sha"] == sha
        and pr["base"]["ref"] == branch
        and pr["base"]["repo"]["full_name"] == REPOSITORY
    ]
    if len(merged) != 1:
        raise Refusal("Revision must be the merge of one pull request")
    pr = merged[0]
    # Fetch all reviews; preserve the latest decisive vote per human reviewer.
    pages = json.loads(
        run(
            [
                "gh",
                "api",
                "--paginate",
                "--slurp",
                f"repos/{REPOSITORY}/pulls/{pr['number']}/reviews?per_page=100",
            ]
        )
    )
    votes = {}
    for page in pages:
        for review in page:
            if (
                review["user"]["type"] == "User"
                and review["user"]["login"] != pr["user"]["login"]
            ):
                if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
                    votes[review["user"]["login"]] = review
    if any(v["state"] == "CHANGES_REQUESTED" for v in votes.values()):
        raise Refusal("Unresolved human change request")
    if not any(
        v["state"] == "APPROVED" and v["commit_id"] == pr["head"]["sha"]
        for v in votes.values()
    ):
        raise Refusal("The merged pull request head needs human approval")
    return branch, sha


def current_revision(branch, sha):
    # GitHub concurrency is not FIFO. Skip old pending runs rather than revert state.
    ref = github(f"repos/{REPOSITORY}/git/ref/heads/{branch}")
    return ref["object"]["sha"] == sha


def locked_backend(metadata):
    backend = metadata.get("backend", {})
    kind = backend.get("type")
    config = backend.get("config", {})
    if kind in {"gcs", "azurerm"}:
        return  # These shared backends lock state natively.
    if kind == "s3" and (
        config.get("use_lockfile") is True or config.get("dynamodb_table")
    ):
        return
    raise Refusal(
        "Approved shared locking backend required; local or unverified backend refused"
    )


def resources(values):
    result = list(values.get("resources", []))
    for module in values.get("child_modules", []):
        result.extend(resources(module))
    return result


def persisted_state(snapshot):
    # Planning can populate prior_state through imports/data lookups. Read the
    # actual backend snapshot first so those additions cannot fake migration.
    if (
        not snapshot.get("lineage")
        or type(snapshot.get("serial")) is not int
        or snapshot["serial"] < 1
    ):
        raise Refusal("Existing persisted backend snapshot required before planning")
    addresses = set()
    for resource in snapshot.get("resources", []):
        if resource.get("mode") != "managed":
            continue
        prefix = resource.get("module", "")
        base = (
            (prefix + "." if prefix else "") + resource["type"] + "." + resource["name"]
        )
        for instance in resource.get("instances", []):
            address = base
            if "index_key" in instance:
                address += "[" + json.dumps(instance["index_key"]) + "]"
            addresses.add(address)
    if not EXISTING_MANAGED_ADDRESSES.issubset(addresses):
        raise Refusal(
            "Original backend snapshot must contain existing managed identities before planning"
        )


def safe_plan(plan):
    previous = resources(
        plan.get("prior_state", {}).get("values", {}).get("root_module", {})
    )
    if not previous:
        raise Refusal("Existing migrated state required; refusing empty state")
    if any(r["address"] == "buildkite_pipeline.rules_lint" for r in previous):
        raise Refusal(
            "Old rules-lint address requires owner migration before activation"
        )
    addresses = {
        resource["address"]
        for resource in previous
        if resource.get("mode") == "managed"
    }
    if not EXISTING_MANAGED_ADDRESSES.issubset(addresses):
        raise Refusal(
            "Migrated state must retain existing organization and pipeline identities"
        )
    for change in plan.get("resource_changes", []):
        actions = change.get("change", {}).get("actions", [])
        if "delete" in actions or "forget" in actions or change.get("previous_address"):
            raise Refusal(
                "Automatic delete, replacement, or state move refused; owner review required"
            )


def generator_prerequisites(plan):
    for resource in resources(plan["planned_values"]["root_module"]):
        if resource["type"] != "buildkite_pipeline":
            continue
        values = resource["values"]
        if ".buildkite/pipeline.py" not in values["steps"]:
            continue
        match = re.fullmatch(
            r"https://github.com/(bazel-contrib/[A-Za-z0-9_.-]+?)(?:\.git)?",
            values["repository"],
        )
        if not match or any(part in {".", ".."} for part in match[1].split("/")):
            raise Refusal(
                "Generator repository is outside the reviewed GitHub organization"
            )
        repo = match[1]
        tree = github(f"repos/{repo}/git/trees/{values['default_branch']}?recursive=1")
        if tree.get("truncated"):
            raise Refusal("Cannot verify generator in truncated repository tree")
        if not any(
            entry["path"] == ".buildkite/pipeline.py"
            and entry["mode"] == "100755"
            and entry["type"] == "blob"
            for entry in tree["tree"]
        ):
            raise Refusal(
                "Pipeline generator must land as executable before infrastructure apply"
            )


def apply(env):
    branch, sha = trusted_revision(env)
    if not current_revision(branch, sha):
        summary("Skipped superseded revision; no apply")
        return
    if not env.get("BUILDKITE_API_TOKEN"):
        raise Refusal("Scoped Buildkite credential missing")
    with tempfile.TemporaryDirectory(prefix="infra-apply-") as directory:
        directory = Path(directory)
        command_env = dict(env, TF_DATA_DIR=str(directory / "data"))
        with (directory / "private.log").open("w") as log:
            run(
                ["tofu", "init", "-input=false", "-lockfile=readonly"],
                stdout=log,
                env=command_env,
            )
            metadata = directory / "data/terraform.tfstate"
            if not metadata.exists():
                raise Refusal("Shared backend metadata absent; no plan or apply")
            locked_backend(json.loads(metadata.read_text()))
            run(["tofu", "validate", "-no-color"], stdout=log, env=command_env)
            summary("Shared locking backend and configuration verified")
            snapshot = json.loads(run(["tofu", "state", "pull"], env=command_env))
            persisted_state(snapshot)
            summary("Persisted managed state verified before planning")
            saved = str(directory / "reviewed.tfplan")
            # Bound contention while retaining backend locking for both commands.
            run(
                [
                    "tofu",
                    "plan",
                    "-input=false",
                    "-lock=true",
                    "-lock-timeout=5m",
                    "-parallelism=2",
                    "-out=" + saved,
                ],
                stdout=log,
                env=command_env,
            )
            plan = json.loads(run(["tofu", "show", "-json", saved], env=command_env))
            safe_plan(plan)
            generator_prerequisites(plan)
            summary("Saved plan and upstream generator prerequisites verified")
            if not current_revision(branch, sha):
                summary("Skipped revision superseded during planning; no apply")
                return
            run(
                [
                    "tofu",
                    "apply",
                    "-input=false",
                    "-lock=true",
                    "-lock-timeout=5m",
                    "-parallelism=2",
                    saved,
                ],
                stdout=log,
                env=command_env,
            )
            summary(f"Applied reviewed merged revision {sha}")


if __name__ == "__main__":
    try:
        apply(os.environ)
    except Refusal as error:
        summary(f"Apply refused or failed: {error}")
        raise SystemExit(1)
