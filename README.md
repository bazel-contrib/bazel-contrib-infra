# bazel-contrib Buildkite

OpenTofu configuration for [bazel-contrib on Buildkite](https://buildkite.com/bazel-contrib).

## Configuration

- `main.tf`: organization settings; IP policies are unmanaged.
- `users.tf`: shared user definitions.
- `cluster_*.tf`: per-project dedicated clusters, hosted queues, default
  queues, and maintainers; cluster secrets are managed outside OpenTofu.
- `pipelines.tf`: shared defaults, repository settings, team lookup, and webhooks.
- `pipelines/*.yml`: dedicated and shared bootstrap templates.
- `team_*.tf`: per-project teams, pipeline access, and member rosters.
- `imports.tf`: declarative imports identifying the organization and `rules-lint` pipeline.

Repository entries override shared defaults; nested `provider_settings` merge
individually. Each pipeline specifies its own color and emoji. Comments explain
less obvious settings using the provider documentation linked below.

Third-party fork PR builds and GitHub workflow access tokens are disabled by
default. `rules_python` opts into fork builds with an approval step before
checkout. Its trusted-contributor `presubmit-auto-run` label skips that step
and starts a fresh build for blocked fork PRs or draft PRs while filtering out
unrelated label changes.

The shared defaults skip queued builds and cancel running builds superseded on
the same branch, except for the default branch and `release/*`. They cancel
builds on deleted branches and ignore closed PR events and duplicate PR builds.
Command steps default to 90 minutes with a 120-minute maximum.

`rules-lint` runs `.buildkite/pipeline.py` from its repository. Its team access and
repository webhook are managed outside this configuration.

To add a pipeline, add a repository entry to `local.pipelines` and a matching
`pipelines/<slug>.yml` bootstrap template. Set `default_team_id` for creation and
`create_webhook = true` to manage its GitHub App webhook. The initial team gets
Manage Build and Read access; add other teams in `team_*.tf`. The Buildkite
GitHub App must have access to repositories with managed webhooks.

## Teams

Each `team_*.tf` file defines a Buildkite team, its pipeline access, and its
member roster. The built-in `everyone` team stays unmanaged.

Organization invitations stay outside OpenTofu. Invite a user to
`bazel-contrib` and wait for acceptance before adding them, or apply fails to
create the membership. Team management uses the existing `graphql` scope.

## Shared BazelCI presubmit pipelines

The shared pipelines run on pushes to each repository’s default branch. The
bootstrap reads `.bcr/presubmit.yml` from the build checkout and delegates
generation and execution to pinned upstream `bazelci.py`. Buildtools uses the
same generator with its existing `.bazelci/presubmit.yml` and runs tasks from the
repository root. Its Buildifier configuration, platform tasks, and target lists
come from that file. Both macOS entries run on the hosted Apple silicon queue.

The adapter provides hosted queues, Python and Bazelisk, and checkout-relative
workspace
validation. The bootstrap verifies the pinned BazelCI, Bazelisk, and uv downloads
with SHA-256 checksums. BazelCI owns the interpretation of the task fields, including
matrices, imports, environment, setup and post-processing commands, working
directories, build, test, run and coverage targets, flags, and sharding.

| Presubmit platform | Buildkite queue | Test environment |
| --- | --- | --- |
| `debian11` | `linux-small` | Pinned BazelCI Debian 11 image |
| `ubuntu2204` | `linux-small` | Pinned BazelCI Ubuntu 22.04 image |
| `macos` and `macos_arm64` | `macos-medium` | Hosted macOS on Apple silicon |
| `windows` | `windows-medium` | Hosted Windows on x86-64 with Bazel file symlinks and runfiles enabled |

Other BazelCI container platforms use the hosted Linux queue for their
architecture. BazelCI project controls such as `buildifier`, `check_docs`,
and `validate_config` can accompany the test module. The adapter runs the
`bcr_test_module` against the checkout. Anonymous-module tests and registry
validation require the BCR service. Bazel's private cloud cache defaults,
retry logging, and GCS index upload require its own infrastructure.
Hosted jobs can still select a remote cache through their Bazel flags. On macOS,
Java uses its normal address selection because Bazel's forced IPv6 preference
can leave the hosted worker without a route to the registry.

Add repositories with a compatible `.bcr/presubmit.yml` to
`local.additional_bcr_repositories` with a default branch and a distinct
Buildkite emoji. The hosted Mac queues run on Apple silicon, so keep configs
requiring separate Intel coverage out of this roster until an Intel queue is
available. Use `local.bcr_macos_jdks` for a
hosted Mac job that requires a local JDK. The adapter installs the pinned JDK
only for macOS jobs in the selected pipeline. Windows workers restore tracked
files to LF by default to match BCR archives and respect explicit
`.gitattributes` line endings.
Keep platforms, flags, targets, and version matrices in the tested repository.
Verify the initial build against a concrete default-branch commit and check the
managed GitHub webhook before counting the repository as covered. The validation
workflow runs the adapter regression tests alongside OpenTofu validation.

## Use

The [automatic apply draft and activation prerequisites](docs/automatic-apply.md)
describe the post-merge workflow. It remains disabled until an authorized owner
approves shared state, locking, credentials, and activation. The local/manual
instructions below describe the existing process, not authorization to migrate
state or apply infrastructure.

Install OpenTofu >= 1.11 and < 2.0. The `buildkite/buildkite` provider needs an
organization administrator API token authorized for `bazel-contrib` with:

- `graphql`
- `read_pipelines` and `write_pipelines`
- `read_clusters` (and `write_clusters` only for REST-backed cluster/queue
  updates; omit `read_secrets_details` and `write_secrets`)
- `read_organization_settings` and `write_organization_settings`

Set `BUILDKITE_API_TOKEN` through your credential manager or shell environment,
then run:

```sh
tofu init
tofu plan -out=buildkite.tfplan
# Review the saved plan before applying.
tofu apply buildkite.tfplan
```

Declarative import blocks associate resources with their Buildkite identities
and can remain after import. Check the plan for unintended changes to provider
settings, team assignments, and webhooks before applying.

If existing state still uses `buildkite_pipeline.rules_lint`, migrate that
address before the first apply with shared pipeline resources:

```sh
tofu state mv 'buildkite_pipeline.rules_lint' 'buildkite_pipeline.pipelines["rules-lint"]'
```

Inspect and back up the existing state first. Run this migration only when the
old address exists and the new address is absent. Removing the old resource
address from configuration also removes its `prevent_destroy` protection; the
import block at the new address does not migrate old state. After migration,
require a reviewed plan with no rules-lint deletion or replacement before apply.

Commit `.terraform.lock.hcl`. State uses the local backend; keep it private and
backed up. Configure shared state with locking before multiple people or CI apply
changes. State, saved plans, local variable values, and credentials are ignored.
Resource lifecycle blocks prevent deletion while their resource blocks remain
in configuration.

## Validation

```sh
tofu init
tofu fmt -check -recursive
tofu validate
```

## Provider reference

- [Authentication](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/index.md)
- [Organization settings](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/organization.md)
- [Clusters](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/cluster.md)
- [Cluster queues](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/cluster_queue.md)
- [Cluster default queue](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/cluster_default_queue.md)
- [Cluster maintainers](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/cluster_maintainer.md)
- [Pipelines](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/pipeline.md)
- [Pipeline teams](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/pipeline_team.md)
- [Teams](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/team.md)
- [Team members](https://github.com/buildkite/terraform-provider-buildkite/blob/v1.48.0/docs/resources/team_member.md)
