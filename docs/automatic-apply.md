# Automatic infrastructure apply

Automatic apply is disabled. Before enabling it, the infrastructure owner must
approve and configure the shared backend, migrate the existing state, set up CI
credentials and private state recovery, and verify GitHub's rules for `main`.

## How it runs

Pull requests run OpenTofu format and configuration checks without infrastructure
credentials. Every push to `main` runs those same checks. A documentation merge
can then deploy any earlier infrastructure changes that are still pending.

GitHub's rules for `main` enforce reviews and required checks. The apply job runs
only for a push to protected `main` in this repository, with
`AUTO_APPLY_ENABLED=true` and the `infrastructure` environment. Its concurrency
group queues up to 100 jobs and allows one apply job at a time. Each job checks
the current commit on `main` before planning and again before applying. If it
was superseded, its summary links the decision to the newer commit SHA.

The job checks for a shared backend with locking and reads the saved state
before planning. It refuses to proceed if the existing organization, rules-lint,
or tar-bzl resource is missing from state, if rules-lint still uses its old
resource address, or if the plan would delete, replace, forget, or move a resource.
It applies the exact saved plan with locking enabled. A state change between
planning and applying can invalidate the plan.

A Buildkite pipeline can be configured before its repository lands the workflow
file it calls. When that file lands, run the pipeline to verify it can upload and
run jobs.

## Before enabling

1. Configure the rules for `main` to require a pull request, approval of its
   latest changes, and the `validate` check. Verify direct pushes are blocked,
   review who can bypass the rules, and protect changes to workflow code. Restrict
   the `infrastructure` environment to `main` deployments. The workflow checks
   that branch protection is present. The repository rules determine what that
   protection requires.
2. Identify and back up the existing authoritative state. Approve a shared
   backend and CI identity, then migrate the state and any old resource
   addresses under the infrastructure owner's direction. Verify resource IDs
   and state lineage privately. Use a backend with locking and prove that a
   second client cannot write while the lock is held.
3. Set `BUILDKITE_API_TOKEN` in the `infrastructure` environment with the
   permissions listed in the [README](../README.md#use). Give the apply job
   access to the approved backend state and lock. Keep these credentials out of
   the validation job.
4. Implement a private recovery destination before enabling apply. OpenTofu can
   change Buildkite and then fail to save state. If that happens, it can leave
   `errored.tfstate` in the runner workspace or emit emergency state in command
   output. The current draft does not preserve either after the runner shuts
   down. Capture recovery material before teardown and keep it out of public
   logs and artifacts.
5. In a test environment, merge a reviewed change and verify the real workflow
   updates a disposable Buildkite pipeline, saves its state, and leaves a
   working pipeline. Also verify lock contention, private state recovery, and
   that delayed older runs cannot displace the run for the newest commit.
   Enable apply after the owner reviews the results.

## When a run fails or skips

Open **Actions → Infrastructure** and open the run's summary. If it says a newer
commit superseded this run, check the run for the SHA shown in the summary. If
there is no successful apply for the current commit, ask a repository maintainer
to check for validation failures, canceled jobs, or a disabled apply setting.

For a failure during initialization, state checks, or planning, send the run URL
and summary to the infrastructure owner. If the job reached **Applying the saved
plan**, Buildkite may already have changed. Wait for the owner to compare saved
state with Buildkite and confirm it is safe to retry. Changing
`AUTO_APPLY_ENABLED` stops future apply jobs from being admitted. Already queued
or running jobs need to be checked in Actions.

## Local validation

```sh
tofu fmt -check -recursive
tofu init -backend=false -input=false -lockfile=readonly
tofu validate -no-color
```

Backend documentation: [locking](https://opentofu.org/docs/language/state/locking/),
[S3](https://opentofu.org/docs/language/settings/backends/s3/),
[GCS](https://opentofu.org/docs/language/settings/backends/gcs/),
and [Azure](https://opentofu.org/docs/language/settings/backends/azurerm/).
