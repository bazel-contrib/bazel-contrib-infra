# Users referenced by clusters and teams.
# Look up Buildkite IDs with the `bk` CLI (requires a token with `graphql` scope):
#   # Your own IDs:
#   bk api --file <(echo 'query Me { viewer { user { id uuid email } } }')
#   # Any active bazel-contrib org member by email:
#   bk api --file <(echo 'query Member { organization(slug: "bazel-contrib") { members(first: 1, email: "user@example.com") { edges { node { user { id uuid name email } } } } } }')
locals {
  user_rickeylev = {
    email          = "richardlev@gmail.com"
    buildkite_id   = "VXNlci0tLTAxODYwOTc3LTgzOTYtNGNlNy1iZmUyLThhZjJjMjM0MDY5NQ=="
    buildkite_uuid = "01860977-8396-4ce7-bfe2-8af2c2340695"
  }
}
