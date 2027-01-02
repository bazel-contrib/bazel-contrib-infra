resource "buildkite_team" "rules_python" {
  name                = "rules_python"
  description         = "Maintainers and contributors for bazel-contrib/rules_python"
  privacy             = "VISIBLE"
  default_team        = false
  default_member_role = "MEMBER"

  lifecycle {
    prevent_destroy = true
  }
}

resource "buildkite_pipeline_team" "rules_python" {
  pipeline_id  = buildkite_pipeline.pipelines["rules-python"].id
  team_id      = buildkite_team.rules_python.id
  access_level = "BUILD_AND_READ"
}

# Users must accept a Buildkite org invite before being added here.
resource "buildkite_team_member" "rules_python" {
  for_each = {
    (local.user_rickeylev.buildkite_id) = "MAINTAINER"
  }

  team_id = buildkite_team.rules_python.id
  user_id = each.key
  role    = each.value
}
