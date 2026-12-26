# Cloud jobs

Each file here is a Claude cloud scheduled task: the frontmatter is its settings and the rest is what it does. A task's saved prompt only says to follow its file, so an edit to the instructions takes effect when it merges.

The settings live in the owner's claude.ai account, which has no way to read them from a repository. After changing any frontmatter, ask Claude Code to "make my cloud scheduled tasks match `repo-tools/jobs`". It should:

- keep one task for each file, or one for each repository where `per-repo: true`, named by `name` with `{repo}` filled in
- clone `radiosilence/repo-tools` along with the task's own repositories, use the `model` given, and attach no connectors
- start it from `schedule`, or from the GitHub event in `on`
- set the prompt to: ``Follow `jobs/<file>` in the radiosilence/repo-tools checkout. The repository to work on is <repo>.`` (the last sentence only where `per-repo: true`)
- report any task that no longer has a file, since only the owner can delete one

Runs count towards the plan's usage. An idle task costs nothing.
