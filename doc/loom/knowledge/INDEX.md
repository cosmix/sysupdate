<!-- generated automatically on knowledge writes — do not edit by hand -->

# Knowledge Index

> Read this index first, then only what it points to: the section for your area in a tier-1 summary (`rg -n '^## ' <file>` lists them) and the tier-2 topics your task touches. A specific question is cheaper to pull than to read — `loom knowledge context --query "..."` returns the matching sections quoted.

## Tier 1 — Summaries

| File | Description | Lines |
| --- | --- | --- |
| [architecture.md](architecture.md) | High-level component relationships, data flow, module dependencies | 180 |
| [entry-points.md](entry-points.md) | Key files agents should read first | 76 |
| [patterns.md](patterns.md) | Architectural patterns discovered in the codebase | 221 |
| [conventions.md](conventions.md) | Coding conventions discovered in the codebase | 198 |
| [mistakes.md](mistakes.md) | Mistakes made and lessons learned - what to avoid | 88 |
| [stack.md](stack.md) | Dependencies, frameworks, and tooling used in the project | 10 |
| [concerns.md](concerns.md) | Technical debt, warnings, and issues to address | 62 |

## Tier 2 — Topics

### architecture

| Topic | Blurb | Lines |
| --- | --- | --- |
| [updater-ordering](architecture/updater-ordering.md) | Updater run order (OrderGate), user-level updaters, Omarchy handling | 13 |

### mistakes

| Topic | Blurb | Lines |
| --- | --- | --- |
| [fake-pacman-fixtures](mistakes/fake-pacman-fixtures.md) | Real piped pacman omits (x/y) prefix; invented fixtures hid empty summaries | 7 |
| [release-tag-before-main](mistakes/release-tag-before-main.md) | Push main before tagging a release | 10 |
| [sandbox-docker-socket](mistakes/sandbox-docker-socket.md) | Run docker with BypassSandbox; seed with -Syu and pass --cap-add SYS_ADMIN | 7 |
| [subagent-format-scope](mistakes/subagent-format-scope.md) | Glob ruff format touches pre-existing unformatted files | 10 |
| [subagent-git-ops](mistakes/subagent-git-ops.md) | Use git show HEAD:path, never stash, to inspect HEAD | 10 |
| [tolerated-test-failures](mistakes/tolerated-test-failures.md) | Never wave through failing tests as pre-existing; fix them | 7 |

### concerns

| Topic | Blurb | Lines |
| --- | --- | --- |
| [pyapp-cpu-variant](concerns/pyapp-cpu-variant.md) | x86_64 binary pins v1 Python; PyApp's v3 default exits silently without AVX2 | 9 |
