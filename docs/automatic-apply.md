# Automatic infrastructure apply

This draft implements a real saved-plan apply after a reviewed pull request is
merged to the default branch. It is **not activated**. The current repository
still has local state and no approved shared backend declaration or CI backend
identity. Do not merge or enable this workflow until those prerequisites are
resolved and reviewed. No backend resource, migration, or credential is created
by this change.

**Unresolved review blocker:** emergency state recovery must be implemented for
the owner-approved private recovery channel before activation. OpenTofu can
write `errored.tfstate` or emit emergency state when backend persistence fails
after resource changes. The current hosted-runner teardown does not preserve
that recovery material durably. Do not activate this draft as-is. Backend,
identity, and private recovery destination remain one unresolved hosting design
decision; do not choose a new storage service or expose plaintext state publicly.

## Flow and trust

1. Pull requests run offline apply-gate tests and OpenTofu format/schema checks.
   They receive no provider/backend credentials. There is no
   `pull_request_target`, privileged `workflow_run`, or manual apply trigger.
2. Every push to main runs the same validation, including documentation-only
   pushes. There is intentionally no push path filter: otherwise a newer docs
   merge could supersede an infrastructure run without scheduling a replacement
   to apply cumulative configuration. Apply additionally requires
   repository variable `AUTO_APPLY_ENABLED=true` and the `infrastructure`
   environment. The disabled/queued/failed/successful job is visible in Actions.
3. The apply script requires a protected default branch, the exact checked-out
   push SHA, an associated merged
   PR targeting this repository's default branch, and a human approval of the
   final PR head. Author/bot approvals, dismissed approvals, and unresolved human
   change requests do not qualify. Direct pushes cannot apply.
4. One concurrency group serializes applies without canceling an active apply.
   Pending runs may be coalesced/reordered by Actions. Runs superseded before
   planning or before apply skip, preventing older pending runs reverting state.
5. OpenTofu initializes the committed backend without migrating state. The script
   rejects local/unknown backends and requires shared locking: GCS/Azure native
   locks, or S3 with `use_lockfile=true` or an existing DynamoDB lock table.
   This allowlist verifies documented locking mechanisms; it does not select or
   provision any of them. Both plan and apply retain `-lock=true` and a five-minute
   contention timeout; no force-unlock path exists.
6. Pull and validate the original persisted backend snapshot before planning.
   Declarative imports/data lookups can populate a plan's `prior_state`, so that
   field alone does not prove state migration. A saved plan must also retain the existing organization, rules-lint, and tar-bzl
   managed state addresses, have no old `rules_lint` address, and have no
   delete/replacement/forget/state move. Empty, unrelated, or data-only state is
   not treated as permission to recreate
   existing infrastructure. Address/backend migrations stay owner operations.
7. Before applying pipeline configurations that invoke `.buildkite/pipeline.py`,
   verify the upstream default-branch tree contains that file as executable.
   Foreign code is inspected as metadata, never executed with apply credentials.
8. Apply the exact saved plan. A competing state update makes it stale and fails
   rather than replanning or disabling locking. Provider failures fail the run.

Plan/state contents and raw provider output currently remain in a private temporary runner
directory, are deleted after the run, and are never uploaded or printed in this
public repository. The step summary records only fixed phase/status messages and
the applied revision. The workflow intentionally exposes no raw diagnostic log;
an owner must diagnose sensitive provider failures in an approved private context.
This redaction is not durable recovery; the unresolved emergency-state blocker
above must be addressed before any activation.
No state or provider cache is shared through Actions artifacts/caches.

## Credentials and activation decisions

Discovery found no repository Actions secrets, variables, or deployment
environments. Organization credential inventory was inaccessible, so organization
availability is **unproven**, not assumed absent. No existing infrastructure apply
service or backend was established by repository/org source searches.

An authorized owner must first identify the authoritative existing state and
approve its shared backend, locking configuration, and workload identity. That
choice is unresolved. Supply the actual backend declaration and least-privilege
cloud auth in a separately reviewed activation change; do not copy laptop
credentials or assume cloud resources exist. If an existing apply service is
identified, integrate there instead of activating a second writer.

Then, with explicit migration/activation authorization:

- Back up and migrate the authoritative existing state, including any required
  address move, preserving resource identity. Verify lineage/serial privately and
  verify the migrated plan contains no unexpected recreation/deletion. This
  workflow never performs migration or imports empty state as a substitute.
- Prove two clients contend on the same state lock and a lock failure cannot
  reach apply. Static tests are not evidence of live backend locking.
- Before activation, the owner must configure default-branch protection requiring
  reviewed pull requests and validation, including changes to privileged workflow
  code. Current main is unprotected; runtime refuses it. Configure the
  `infrastructure` environment for protected default-branch deployments only.
  Scope its Buildkite credential to bazel-contrib and the provider-required
  operations listed in README; backend identity gets only state/lock operations
  for the approved state location. Supply credentials only to the apply job.
  Add narrowly scoped OIDC permissions/auth only after a real identity is known.
- Ensure reviewed-merge requirements are satisfied and the upstream generator
  prerequisites have landed. Confirm queue tools/access and webhook permissions
  before enabling new pipelines.
- Review CodeRabbit and required CI on this draft's current head; review and merge
  the final activation change, then set the enable variable through the owner.
  No manual apply is part of this task's current authorization.
- Capture the first actual automatic run's reviewed commit, state-lock evidence,
  result, and real pipeline execution. Green tests, a plan, or merging this draft
  do not prove deployment. Keep the issue open until real apply evidence exists.

For a failed run, retain its failure status and fix the cause in a reviewed PR.
Rerun an existing eligible run only through normal Actions controls. Superseded
commits skip. Disable `AUTO_APPLY_ENABLED` to stop future applies; do not cancel a
live apply, delete state, disable locking, or force-unlock to recover capacity.

## Local validation (no infrastructure apply)

```sh
python3 -m unittest discover -s scripts -p '*_test.py' -v
tofu fmt -check -recursive
tofu init -backend=false -input=false -lockfile=readonly
tofu validate -no-color
```

Tests fake all infrastructure commands and cover success ordering, locked saved
plans, forks/manual events/direct pushes, approval checks, stale revisions,
missing credentials, local/unlocked backends, empty/old/destructive state,
generator prerequisites, and failures. They do not claim real deployment.

Backend references: [locking](https://opentofu.org/docs/language/state/locking/),
[S3](https://opentofu.org/docs/language/settings/backends/s3/),
[GCS](https://opentofu.org/docs/language/settings/backends/gcs/), and
[Azure](https://opentofu.org/docs/language/settings/backends/azurerm/).
