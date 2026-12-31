locals {
  pipeline_defaults = {
    # Default cluster provided by Buildkite, with their hosted runners
    cluster_id     = "Q2x1c3Rlci0tLTAzZWEwNWYxLTM5Y2QtNGQwYy1iZWZhLWVkNmQ1Mjc2YjIzOQ=="
    default_branch = "main"
    # Branch-push filter; pull requests use their separate filter below.
    branch_configuration = "main"
    visibility           = "PUBLIC"
    allow_rebuilds       = true
    # Skip queued and cancel running builds superseded on the same branch.
    skip_intermediate_builds   = true
    cancel_intermediate_builds = true
    # Limit command step time on hosted agents.
    default_timeout_in_minutes = 90
    maximum_timeout_in_minutes = 120
    # Initial team gets Manage Build and Read access; null leaves imported access unchanged.
    default_team_id = null
    # Create a GitHub App webhook for this repository through Buildkite.
    create_webhook = false
    provider_settings = {
      build_branches = false
      # Trigger when a GitHub check run finishes, for chaining CI systems.
      build_check_run_completed = false
      # Trigger when GitHub creates a branch or tag.
      build_create_event = false
      # Trigger on a new GitHub deployment status.
      build_deployment_status_created = false
      # Trigger from comments on pull requests, using the command word below.
      build_issue_comment_created = false
      # Trigger on authenticated GitHub issues webhook events.
      build_issues = false
      # Trigger required checks for GitHub merge queue groups.
      build_merge_group_checks_requested     = false
      build_pull_request_base_branch_changed = false
      build_pull_request_converted_to_draft  = false
      # Trigger when a pull request leaves the merge queue; requires PR builds.
      build_pull_request_dequeued = false
      # Trigger on pull request title or description edits.
      build_pull_request_edited                 = false
      build_pull_request_review_comment_created = false
      # Only pipelines with a trusted approval gate should opt into fork builds.
      build_pull_request_forks            = false
      build_pull_request_labels_changed   = false
      build_pull_request_ready_for_review = false
      build_pull_request_reopened         = false
      # Test the synthetic merge with the base branch instead of the PR head.
      build_pull_request_merge_commits    = false
      build_pull_request_review_dismissed = false
      build_pull_request_review_requested = false
      build_pull_request_review_submitted = false
      # Trigger when a pull request is added to a stack; requires PR builds.
      build_pull_request_stacks = false
      build_pull_requests       = true
      # Includes newly created draft releases.
      build_release_created = false
      # Trigger when a GitHub release is published.
      build_release_published = false
      # Trigger on non-prerelease publication, excluding drafts and prereleases.
      build_release_released       = false
      build_tags                   = false
      cancel_deleted_branch_builds = true
      # Cancel running builds for a merge group removed from the queue.
      cancel_when_merge_group_destroyed = false
      # Pipelines can opt in when their jobs require GitHub workflow tokens.
      github_workflow_access_tokens_enabled = false
      # Apply filter_condition before creating builds.
      filter_enabled = false
      # Prevent caching PRs whose source branch is the default branch.
      ignore_default_branch_pull_requests = false
      # Command that requests a build in a pull request conversation comment.
      issue_comment_command_word = "/bk"
      # Require the entire trimmed comment to match, ignoring case.
      issue_comment_match_mode = "exact"
      # Represent fork branches as owner:branch so branch filters distinguish them.
      prefix_pull_request_fork_branch_names = true
      # Reserve buildkite/ status contexts when the organization also enforces this.
      prevent_custom_statuses_from_using_buildkite_prefix = true
      # Report blocked builds as pending to repository status checks.
      publish_blocked_as_pending = true
      # Publish a repository commit status for each job.
      publish_commit_status_per_step = false
      # Publish the overall build status to the repository provider.
      publish_commit_status = true
      # Apply the PR-specific branch filter independently of branch_configuration.
      pull_request_branch_filter_enabled = false
      # Command that requests a build in an inline pull request review comment.
      review_comment_command_word = "/bk"
      # Require the entire trimmed review comment to match, ignoring case.
      review_comment_match_mode = "exact"
      # Give pull request builds a distinct repository status context.
      separate_pull_request_statuses       = false
      skip_builds_for_closed_pull_requests = true
      # Suppress duplicate builds for the same commit and branch.
      skip_builds_for_existing_commits = false
      # Suppress PR builds if the commit and branch already have a build.
      skip_pull_request_builds_for_existing_commits = true
      # Use GitHub code events rather than deployment or fork events.
      trigger_mode = "code"
      # Use the previous merge group as the diff base for agent if_changed checks.
      use_merge_group_base_commit_for_git_diff_base = false
      # Name per-job commit statuses after step keys; requires per-step status publishing.
      use_step_key_as_commit_status = false
      # Buildkite expression evaluated only when filter_enabled is true.
      filter_condition = ""
      # Branch pattern evaluated only when the PR branch filter is enabled.
      pull_request_branch_filter_configuration = ""
    }
  }

  # Add repositories here. Override shared settings only when needed.
  pipelines = {
    rules-lint = {
      color       = "#FFDAB9"
      emoji       = ":broom:"
      name        = "rules_lint"
      description = "Run static analysis tools with Bazel"
      repository  = "https://github.com/bazel-contrib/rules_lint.git"
      provider_settings = {
        # Run postsubmit checks on the inherited main branch filter.
        build_branches = true
      }
    }
    rules-python = {
      color       = "#3776AB"
      emoji       = ":python:"
      name        = "rules_python"
      description = "Build and test Bazel Python rules"
      repository  = "https://github.com/bazel-contrib/rules_python.git"
      cluster_id  = buildkite_cluster.rules_python.id
      # Build main pushes so postsubmit builds can warm BuildBuddy caches using a
      # main-only secret policy (fork PRs stay prefixed via pipeline_defaults).
      provider_settings = {
        build_branches = true
      }
      # Initial team gets Manage Build and Read access; null leaves imported access unchanged.
      default_team_id = data.buildkite_team.everyone.id
      # Create a GitHub App webhook for this repository through Buildkite.
      create_webhook = true
      provider_settings = {
        # Build main pushes (scoped by branch_configuration = "main") without double-building PR branches.
        build_branches = true
        # Support rules_python's GitHub Merge Queue on main.
        build_merge_group_checks_requested = true
        cancel_when_merge_group_destroyed  = true
        # The stored rules-python bootstrap gates forks before checkout.
        build_pull_request_forks = true
        # Rebuild when `presubmit-auto-run` is added (unblocking fork PRs and starting
        # draft PRs) instead of skipping because the blocked `opened` build already exists.
        # Safe without existing-commit deduplication because branch builds only run on `main`.
        build_pull_request_labels_changed             = true
        build_pull_request_ready_for_review           = true
        build_pull_request_reopened                   = true
        skip_pull_request_builds_for_existing_commits = false
        filter_enabled                                = true
        # Allow non-PR builds and non-draft (or `presubmit-auto-run` labeled) PRs.
        # On `pull_request` label events, only build when `presubmit-auto-run` is added
        # to a fork or draft PR so other label edits do not cancel running builds.
        filter_condition = chomp(<<-EOT
          (
            build.pull_request.id == null ||
            !build.pull_request.draft ||
            (build.pull_request.labels != null && build.pull_request.labels includes 'presubmit-auto-run')
          ) && (
            build.source_event != 'pull_request' ||
            (build.source_action != 'labeled' && build.source_action != 'unlabeled') ||
            (
              build.source_action == 'labeled' &&
              build.pull_request.label == 'presubmit-auto-run' &&
              (build.pull_request.repository.fork == true || build.pull_request.draft == true)
            )
          )
        EOT
        )
      }
    }
    tar-bzl = {
      color       = "#D1C4E9"
      emoji       = ":file_cabinet:"
      name        = "tar.bzl"
      description = "Build and test Bazel tar archive rules"
      repository  = "https://github.com/bazel-contrib/tar.bzl.git"
      # Initial team gets Manage Build and Read access; null leaves imported access unchanged.
      default_team_id = data.buildkite_team.everyone.id
      # Create a GitHub App webhook for this repository through Buildkite.
      create_webhook = true
    }
  }

  # BCR tasks may run setup and post-processing commands from the checkout.
  # Build automatically only on the repository's default branch.
  bcr_pipeline_defaults = {
    pipeline_template = "bcr-presubmit"
    default_team_id   = data.buildkite_team.everyone.id
    create_webhook    = true
    provider_settings = {
      build_branches      = true
      build_pull_requests = false
    }
  }

  bcr_pipelines = {
    buildtools = {
      color                  = "#B3E5FC"
      emoji                  = ":toolbox:"
      name                   = "buildtools"
      description            = "Build and test Bazel buildtools"
      repository             = "https://github.com/bazel-contrib/buildtools.git"
      bazelci_project_config = ".bazelci/presubmit.yml"
    }
    yq-bzl = {
      color       = "#C6DBEF"
      emoji       = ":yaml:"
      name        = "yq.bzl"
      description = "Run the BCR presubmit for yq.bzl on Linux, macOS, and Windows"
      repository  = "https://github.com/bazel-contrib/yq.bzl.git"
    }
    jq-bzl = {
      color       = "#D5E8D4"
      emoji       = ":json:"
      name        = "jq.bzl"
      description = "Run the BCR presubmit for the Bazel jq rules"
      repository  = "https://github.com/bazel-contrib/jq.bzl.git"
    }
    rules-oci = {
      color       = "#FFF2CC"
      emoji       = ":oci:"
      name        = "rules_oci"
      description = "Run the BCR presubmit for Bazel OCI image rules"
      repository  = "https://github.com/bazel-contrib/rules_oci.git"
    }
  }

  # Each checkout supplies its own presubmit matrix, targets, flags, and working
  # directories at build time.
  additional_bcr_repositories = {
    "bazel-gazelle"                = { branch = "master", emoji = ":deer:" }
    "bazel-lib"                    = { branch = "main", emoji = ":books:" }
    "bazel_features"               = { branch = "main", emoji = ":sparkles:" }
    "jdk_catalog"                  = { branch = "main", emoji = ":coffee:" }
    "rules-template"               = { branch = "main", emoji = ":clipboard:" }
    "rules_aws"                    = { branch = "main", emoji = ":aws:" }
    "rules_bazel_integration_test" = { branch = "main", emoji = ":test_tube:" }
    "rules_d"                      = { branch = "main", emoji = ":large_blue_diamond:" }
    "rules_devicetree"             = { branch = "main", emoji = ":deciduous_tree:" }
    "rules_distroless"             = { branch = "main", emoji = ":feather:" }
    "rules_foreign_cc"             = { branch = "main", emoji = ":gear:" }
    "rules_fuzzing"                = { branch = "main", emoji = ":game_die:" }
    "rules_jvm"                    = { branch = "main", emoji = ":electric_plug:" }
    "rules_nodejs"                 = { branch = "main", emoji = ":nodejs:" }
    "rules_ruby"                   = { branch = "main", emoji = ":ruby:" }
    "rules_runfiles_group"         = { branch = "main", emoji = ":open_file_folder:" }
    "rules_scala"                  = { branch = "master", emoji = ":scala:" }
  }

  # Hosted macOS images do not include the local JDK required by these jobs.
  bcr_macos_jdks = {
    rules_jvm = "17"
  }

  additional_bcr_pipelines = {
    for repository, settings in local.additional_bcr_repositories :
    replace(replace(repository, "_", "-"), ".", "-") => {
      name                 = repository
      description          = "Run the BCR presubmit for ${repository}"
      repository           = "https://github.com/bazel-contrib/${repository}.git"
      color                = "#DDE9F6"
      emoji                = settings.emoji
      default_branch       = settings.branch
      branch_configuration = settings.branch
      bcr_macos_jdk        = lookup(local.bcr_macos_jdks, repository, "")
    }
  }

  configured_bcr_pipelines = {
    for slug, repository in merge(local.bcr_pipelines, local.additional_bcr_pipelines) : slug => merge(local.bcr_pipeline_defaults, repository)
  }

  pipeline_settings = {
    for slug, settings in merge(local.pipelines, local.configured_bcr_pipelines) : slug => merge(local.pipeline_defaults, settings, {
      # Keep every default-branch and release-branch build.
      intermediate_builds_branch_filter = "* !${try(settings.default_branch, local.pipeline_defaults.default_branch)} !release/*"
      provider_settings                 = merge(local.pipeline_defaults.provider_settings, try(settings.provider_settings, {}))
    })
  }
}

# New pipelines need an initial team. Existing pipeline team access stays unmanaged.
data "buildkite_team" "everyone" {
  slug = "everyone"
}

resource "buildkite_pipeline" "pipelines" {
  for_each = local.pipeline_settings

  name                                     = each.value.name
  slug                                     = each.key
  description                              = each.value.description
  repository                               = each.value.repository
  cluster_id                               = each.value.cluster_id
  default_branch                           = each.value.default_branch
  branch_configuration                     = each.value.branch_configuration
  visibility                               = each.value.visibility
  color                                    = each.value.color
  emoji                                    = each.value.emoji
  allow_rebuilds                           = each.value.allow_rebuilds
  skip_intermediate_builds                 = each.value.skip_intermediate_builds
  skip_intermediate_builds_branch_filter   = each.value.intermediate_builds_branch_filter
  cancel_intermediate_builds               = each.value.cancel_intermediate_builds
  cancel_intermediate_builds_branch_filter = each.value.intermediate_builds_branch_filter
  default_timeout_in_minutes               = each.value.default_timeout_in_minutes
  maximum_timeout_in_minutes               = each.value.maximum_timeout_in_minutes
  default_team_id                          = each.value.default_team_id
  provider_settings                        = each.value.provider_settings
  # Render bootstrap scripts into stored YAML so the target repos need no Buildkite files.
  steps = chomp(templatefile("${path.module}/pipelines/${try(each.value.pipeline_template, each.key)}.yml", {
    # Preserve shell dollars through Buildkite's stored pipeline interpolation.
    bcr_macos_jdk          = try(each.value.bcr_macos_jdk, "")
    bcr_pipeline           = indent(6, replace(chomp(file("${path.module}/scripts/bcr_pipeline.py")), "$", "$$"))
    bazelci_project_config = try(each.value.bazelci_project_config, "")
  }))

  # Wait until dedicated cluster queues and default queues exist before
  # switching pipelines.
  depends_on = [
    buildkite_cluster_default_queue.rules_python,
    buildkite_cluster_queue.rules_python_linux_medium,
    buildkite_cluster_queue.rules_python_macos_medium,
  ]

  lifecycle {
    prevent_destroy = true
  }
}

resource "buildkite_pipeline_webhook" "pipelines" {
  for_each = { for slug, settings in local.pipeline_settings : slug => settings if settings.create_webhook }

  pipeline_id = buildkite_pipeline.pipelines[each.key].id
  repository  = each.value.repository
}
