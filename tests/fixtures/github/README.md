# GitHub API answers for tests

Hand-written in the shape of the GitHub REST API (version 2022-11-28) and trimmed to the fields
`adapters/vcs/github.py` reads plus a few neighbours. Not recorded from a live account: the owner
`octo-sandbox`, the logins and the SHAs are made up, so no real account data lands in the repository.

- `pull_request.json` — `GET /repos/{owner}/{repo}/pulls/{number}` (JSON).
- `pull_request.diff` — the same address with `Accept: application/vnd.github.diff`.
- `files_page.json` — one page of `GET /repos/{owner}/{repo}/pulls/{number}/files`; the binary file
  has no `patch`, as GitHub sends it.

Comments and the `/user` answer are built inside the tests, because each test needs other authors.
