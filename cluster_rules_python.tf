# Isolates rules_python queues and cluster-scoped secrets (e.g., BuildBuddy
# credentials), which are managed outside OpenTofu in Buildkite.
resource "buildkite_cluster" "rules_python" {
  # Provider v1.48.0 docs note names may contain only letters and numbers.
  name        = "RulesPython"
  description = "Isolated Buildkite cluster for bazel-contrib/rules_python"
  emoji       = ":python:"
  color       = "#3776AB"

  lifecycle {
    prevent_destroy = true
  }
}

resource "buildkite_cluster_queue" "rules_python_linux_small" {
  cluster_id  = buildkite_cluster.rules_python.id
  key         = "linux-small"
  description = "Default Linux hosted queue (2 vCPU, 4 GB RAM) for setup steps"

  # Omit `linux = { agent_image_ref = ... }` (experimental/preview) so Buildkite
  # uses its default managed Ubuntu hosted image.
  hosted_agents = {
    instance_shape = "LINUX_AMD64_2X4"
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "buildkite_cluster_queue" "rules_python_linux_medium" {
  cluster_id  = buildkite_cluster.rules_python.id
  key         = "linux-medium"
  description = "Linux hosted queue (4 vCPU, 16 GB RAM) for Bazel test jobs"

  hosted_agents = {
    instance_shape = "LINUX_AMD64_4X16"
  }

  lifecycle {
    prevent_destroy = true
  }
}

# Queue keys match the platform jobs emitted by rules_python's pipeline.
resource "buildkite_cluster_queue" "rules_python_macos_medium" {
  cluster_id  = buildkite_cluster.rules_python.id
  key         = "macos-medium"
  description = "Apple silicon hosted queue for macOS artifact builds"

  hosted_agents = {
    instance_shape = "MACOS_ARM64_M4_6X28"
  }

  lifecycle {
    prevent_destroy = true
  }
}

# The Buildkite provider does not accept hosted Windows instance shapes.
# Provision windows-medium (WINDOWS_AMD64_4X16) through Buildkite's queues API
# before routing rules_python builds to this cluster.

# Ensures the `setup` step (which omits `agents.queue`) lands on `linux-small`.
resource "buildkite_cluster_default_queue" "rules_python" {
  cluster_id = buildkite_cluster.rules_python.id
  queue_id   = buildkite_cluster_queue.rules_python_linux_small.id

  lifecycle {
    prevent_destroy = true
  }
}

locals {
  # RulesPython cluster maintainers. Always set `uuid`; `email` is optional
  # documentation for readability (omit it to avoid publishing an email).
  # Look up a UUID with the `bk` CLI (requires a token with `graphql` scope):
  #   # Your own UUID:
  #   bk api --file <(echo 'query Me { viewer { user { uuid email } } }')
  #   # Any active bazel-contrib org member by email:
  #   bk api --file <(echo 'query Member { organization(slug: "bazel-contrib") { members(first: 1, email: "user@example.com") { edges { node { user { uuid name email } } } } } }')
  rules_python_cluster_maintainers = [
    {
      email = "richardlev@gmail.com"
      uuid  = "01860977-8396-4ce7-bfe2-8af2c2340695"
    },
  ]
}

resource "buildkite_cluster_maintainer" "rules_python" {
  for_each = toset([for m in local.rules_python_cluster_maintainers : m.uuid])

  cluster_uuid = buildkite_cluster.rules_python.uuid
  user_uuid    = each.value
}
