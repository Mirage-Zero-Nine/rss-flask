# Working on rss-flask

## GitHub workflow

- Use `Mirage-Zero-Nine/rss-flask` on GitHub. Start a topic branch from an
  up-to-date `origin/master` and preserve any work that is already in progress.
- For changes made on the owner's behalf, use `Mirage-Zero-Nine` for the
  Git author and committer, with an email linked to that GitHub account.
  Check both identities with `git var GIT_AUTHOR_IDENT` and
  `git var GIT_COMMITTER_IDENT`. Keep machine names out of GitHub commits.
- Push only the topic branch. Verify the authenticated GitHub account is
  `Mirage-Zero-Nine` before opening and merging a pull request into `master`.
  Check the commits and diff, then merge the reviewed head through GitHub.
  If PR access is unavailable, keep the branch and report the blocker.
  Never push changes directly to `master`.
- Verify the merge on `origin/master` before deleting the merged branch.
  Keep deployment separate and wait for explicit deployment authorization.

## Validation

Use the development dependencies in `requirements-dev.txt`. Run
`python -m pytest` and `python -m pyright` for code changes. Use synthetic
data and an isolated Redis instance for retention tests. Keep route handlers
cache-only for article content. Only refresh jobs fetch upstream articles.
Keep credentials, local configuration, logs and deployment files out of Git.
