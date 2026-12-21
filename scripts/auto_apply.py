#!/usr/bin/env python3
"""Apply the saved OpenTofu plan in the protected main-branch workflow."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

REPOSITORY = "bazel-contrib/bazel-contrib-infra"
EXISTING_MANAGED_ADDRESSES = {
    "buildkite_organization.settings",
    'buildkite_pipeline.pipelines["rules-lint"]',
    'buildkite_pipeline.pipelines["tar-bzl"]',
}
OLD_RULES_LINT_ADDRESS = "buildkite_pipeline.rules_lint"
LOCK_OPTIONS = ["-input=false", "-lock=true", "-lock-timeout=5m", "-parallelism=2"]


class Refusal(Exception):
    """An operator-facing failure safe to print in public Actions logs."""


def run(command, failure, *, env=None):
    try:
        result = subprocess.run(command, capture_output=True, text=True, env=env)
    except OSError:
        raise Refusal(f"Could not start {command[0]}. {failure}") from None
    if result.returncode:
        raise Refusal(f"{failure} (exit {result.returncode})")
    return result.stdout


def summary(message):
    print(message, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as output:
            output.write(message + "\n")


def main_tip():
    tip = run(
        ["gh", "api", f"repos/{REPOSITORY}/git/ref/heads/main", "--jq", ".object.sha"],
        "Could not read the current main commit from GitHub. "
        "Check GitHub Actions availability or ask a repository maintainer to check the job token.",
    ).strip()
    if len(tip) != 40:
        raise Refusal(
            "GitHub did not return a main commit. Ask a repository maintainer to check the workflow."
        )
    return tip


def locked_backend(metadata_path):
    try:
        backend = json.loads(metadata_path.read_text()).get("backend") or {}
    except FileNotFoundError:
        backend = {}
    except (OSError, ValueError):
        raise Refusal(
            "Could not read OpenTofu's backend configuration. Ask the state owner to check initialization."
        ) from None
    kind = backend.get("type")
    config = backend.get("config") or {}
    if kind in {"gcs", "azurerm"}:
        return
    if kind == "s3" and (
        config.get("use_lockfile") is True or config.get("dynamodb_table")
    ):
        return
    raise Refusal(
        "OpenTofu is missing an approved shared backend with locking. "
        "Ask the state owner to finish backend setup and migration before enabling apply."
    )


def check_existing_state(command_env):
    addresses = set(
        run(
            ["tofu", "state", "list"],
            "OpenTofu could not read the saved state. "
            "Ask the state owner to check the backend credentials and confirm the existing state was migrated.",
            env=command_env,
        ).splitlines()
    )
    if OLD_RULES_LINT_ADDRESS in addresses:
        raise Refusal(
            "The saved state still uses the old rules-lint resource address. "
            "Ask the state owner to migrate it before rerunning."
        )
    missing = EXISTING_MANAGED_ADDRESSES - addresses
    if missing:
        raise Refusal(
            "The saved state is missing " + ", ".join(sorted(missing)) + ". "
            "Ask the state owner to verify that the workflow points to the migrated backend and workspace."
        )


def managed_addresses(module):
    addresses = {
        resource["address"]
        for resource in module.get("resources", [])
        if resource.get("mode") == "managed"
    }
    for child in module.get("child_modules", []):
        addresses.update(managed_addresses(child))
    return addresses


def check_plan(plan):
    previous = plan.get("prior_state", {}).get("values", {}).get("root_module", {})
    if EXISTING_MANAGED_ADDRESSES - managed_addresses(previous):
        raise Refusal(
            "The plan is missing existing Buildkite resources that should already be managed. "
            "Ask the state owner to check the saved state and those resources in Buildkite."
        )
    for resource in plan.get("resource_changes", []):
        actions = resource["change"]["actions"]
        if "delete" in actions or "forget" in actions or resource.get("previous_address"):
            raise Refusal(
                "The plan would delete, replace, forget, or move a resource. "
                "Ask the state owner to review the private plan before proceeding."
            )


def apply(env):
    sha = env.get("GITHUB_SHA")
    if not sha:
        raise Refusal("Start this job from the Infrastructure workflow on main.")
    if run(["git", "rev-parse", "HEAD"], "Could not read the checkout commit.").strip() != sha:
        raise Refusal(
            "The checkout does not match the workflow commit. "
            "Ask a repository maintainer to check the workflow."
        )
    tip = main_tip()
    if tip != sha:
        summary(f"Skipped {sha} because main is now {tip}. Check the Infrastructure run for {tip}.")
        return
    if not env.get("BUILDKITE_API_TOKEN"):
        raise Refusal(
            "The Buildkite API token is missing. Ask a repository maintainer to set "
            "BUILDKITE_API_TOKEN in the infrastructure GitHub environment."
        )
    with tempfile.TemporaryDirectory(prefix="infra-apply-") as directory:
        directory = Path(directory)
        command_env = dict(env, TF_DATA_DIR=str(directory / "data"))
        run(
            ["tofu", "init", "-input=false", "-lockfile=readonly"],
            "OpenTofu could not initialize. Ask the state owner to check the backend configuration, "
            "backend credentials, and provider lockfile.",
            env=command_env,
        )
        locked_backend(directory / "data/terraform.tfstate")
        check_existing_state(command_env)
        saved = str(directory / "apply.tfplan")
        run(
            ["tofu", "plan", *LOCK_OPTIONS, "-out=" + saved],
            "OpenTofu could not prepare a plan. Ask the state owner to check for another run holding "
            "the state lock, then check backend access and Buildkite credentials.",
            env=command_env,
        )
        raw_plan = run(
            ["tofu", "show", "-json", saved],
            "OpenTofu could not read the saved plan. Ask the state owner to inspect the workflow.",
            env=command_env,
        )
        try:
            check_plan(json.loads(raw_plan))
        except (KeyError, TypeError, ValueError):
            raise Refusal(
                "OpenTofu returned an unreadable plan. Ask the state owner to check the workflow's OpenTofu version."
            ) from None
        tip = main_tip()
        if tip != sha:
            summary(
                f"Skipped {sha} after planning because main is now {tip}. "
                f"Check the Infrastructure run for {tip}."
            )
            return
        summary(f"Applying the saved plan for {sha}.")
        run(
            ["tofu", "apply", *LOCK_OPTIONS, saved],
            "OpenTofu apply failed. Buildkite may already have changed. "
            "Send this Actions run URL to the state owner and wait for them to verify state before retrying.",
            env=command_env,
        )
        summary(f"Apply completed for {sha}.")


if __name__ == "__main__":
    try:
        apply(os.environ)
    except Refusal as error:
        summary(str(error))
        raise SystemExit(1)
