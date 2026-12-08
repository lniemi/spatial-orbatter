# Contributing to spatial-orbatter

How the repository is branched, checked, versioned and released. The short version: work
happens on short feature branches merged into `develop` through pull requests; `develop`
produces the rolling `dev` build and the documentation site; a pull request from
`develop` into `master` is a release.

## 1. Branches

| Branch | What it is | Takes |
|---|---|---|
| `develop` | The default branch. Everything that has passed review and the quick tests | pull requests from feature branches |
| `master` | Released code only. Every merge is a release, tagged `vX.Y.Z` | the release pull request from `develop` |
| `feature/<slug>` | One piece of work, merged within days | pushes |

Both long-lived branches are protected: no direct pushes, pull requests only, and the
required checks (§5) must pass. There are no release or hotfix branches before 1.0; a
fix to a release goes into `develop` and out with the next release.

```mermaid
%%{init: {'gitGraph': {'mainBranchName': 'master'}, 'theme': 'neutral'}}%%
gitGraph
    commit id: "release" tag: "v0.2.0"
    branch develop order: 2
    checkout develop
    commit id: "docs frozen as 0.2.0"
    branch feature/orbat-chart order: 3
    checkout feature/orbat-chart
    commit
    commit
    checkout develop
    merge feature/orbat-chart id: "dev build 0.2.1"
    commit id: "prepare 0.3.0 (dev build 0.2.2)"
    checkout master
    merge develop id: "release PR, full tests" tag: "v0.3.0"
    checkout develop
    commit id: "dev build 0.3.1"
```

Branch names are lowercase and hyphenated with a type prefix (`feature/`, `fix/`,
`docs/`, `ci/`), optionally with an issue number: `feature/142-orbat-chart`. The prepare
step makes its own `prepare/X.Y.Z` branch.

## 2. Working flow

1. Branch from `develop`: `git switch -c feature/<slug> origin/develop`.
2. Commit and push as often as you like. Pushes to a feature branch run nothing.
3. Open the pull request into `develop` as a **draft** while the work is still being
   verified. Drafts run no checks either.
4. Run the tests locally (§4), then mark the pull request **Ready for review**. That runs
   CI once: code style, the title check, the quick tests and, if `website/` changed, the
   docs build.
5. Merge with **Create a merge commit**. The merge rebuilds the `dev` pre-release and,
   for documentation changes, republishes the site.

Claude sessions work the same way: one feature branch per piece of work, the local tests
before the pull request is marked ready, and releases only when asked.

## 3. Commit messages and pull request titles

Conventional Commits: `type(scope): subject`, for example `feat(editor): day/night terminator`.

- Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`,
  `chore`, `revert`.
- The scope is optional and free: usually the module (`editor`, `scenario`, `remote`,
  `core`, `website`).
- A breaking change gets `!` (`feat(scenario)!: ...`) and a `BREAKING CHANGE:` footer.

The `commit-msg` hook checks commits locally, and `pr-title-lint` checks pull request
titles. Titles matter more than commits: they become the merge commits' titles and the
lines of the changelog the prepare step writes.

## 4. Local setup and tests

```bash
python create_qgis_venv.py
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pre-commit install --install-hooks
cd plugin && python build_dev.py setup   # links the plugin into QGIS as 'spatial-orbatter'
```

Before marking a pull request ready:

```bash
pre-commit run --all-files     # the code-style check CI runs
dev/remote/test.sh             # the quick tests, as CI runs them
```

`dev/remote/test.sh` runs pytest in a fresh `qgis/qgis:ltr` container on a virtual display,
exactly as CI's quick tier does, and costs no Actions minutes. `QGIS_TAG=latest
dev/remote/test.sh` tests against the latest QGIS; arguments go to pytest. It needs
Docker; `pytest` in the virtual environment above is the quicker, less faithful option.

`dev/remote/matrix.sh` runs the import check, the tests and the editor's smoke run on every
supported QGIS release (3.40 to 4.4), each in its own container. Run it when a change
touches a QGIS or Qt API; it also costs no Actions minutes.

`dev/windows/run.sh` does the same on Windows 11, in a virtual machine `dev/windows` builds
on a Linux machine with KVM (see its README). Use it for anything Windows-sensitive: file
paths, the Qt JavaScript engine, anything that starts a process.

`mypy` is local-only: it needs the QGIS and PyQt runtime to resolve imports, and the code
is not fully typed yet.

## 5. CI and Actions minutes

CI is tiered so that a pull request gets its answer in minutes. Installing QGIS on a
Windows runner alone takes a quarter of an hour, and the full matrix about 100 runner
minutes, so the slow jobs run where a bug would otherwise reach users:

| Event | Runs | Cost |
|---|---|---|
| Push to a feature branch | nothing | 0 |
| Draft pull request | nothing | 0 |
| Ready pull request into `develop` | `code-style`, `lint-title`, the quick tests (Linux, QGIS LTR), `Docs build` if `website/` changed | ≈ 6 to 8 Linux minutes |
| Merge into `develop` | the `dev` pre-release; the site if `website/` changed | ≈ 4 to 7 Linux minutes |
| Release pull request into `master` | the same checks, `Release version`, and the full tests (Linux and Windows, QGIS LTR and latest) | ≈ 100 runner minutes |
| Merge into `master` | the release: tag, GitHub release, plugin zip | ≈ 3 Linux minutes |

The rules behind the table:

- **One live run per pull request.** A new push cancels the run still going for the
  previous one.
- **Paths.** Changes only under `website/`, `dev/` or to Markdown files skip the tests.
  The `Tests` check still reports, passing when there was nothing to test, so such a
  pull request is not left waiting for a required check that never starts. `Docs build`
  works the same way the other way round.
- **The `ci-full` label.** On a pull request into `develop` it runs the full matrix at
  once, and on every later push while it stays. Use it for changes that are
  QGIS-version-specific or Windows-sensitive (file paths, the Qt JavaScript engine).
- **Timeouts** on every job, so a hung run ends.

| Workflow | Runs on | Does |
|---|---|---|
| `ci.yml` | ready pull requests into `develop` and `master` | `code-style` (pre-commit), `Tests` (calls `tests.yml`), `Release version` (into `master` only) |
| `tests.yml` | called by `ci.yml` and `ci-full.yml` | pytest in `qgis/qgis` on Linux; with `full`, also the latest QGIS and Windows |
| `ci-full.yml` | the `ci-full` label added to a pull request into `develop` | the full matrix |
| `pr-title-lint.yml` | ready pull requests into `develop` and `master` | `lint-title`: Conventional Commit titles |
| `docs.yml` | pull requests (build check), pushes to `develop` touching `website/`, manual runs | `Docs build`, and publishing the site to GitHub Pages |
| `dev-build.yml` | pushes to `develop`, manual runs | the rolling `dev` pre-release |
| `release.yml` | pushes to `master` | the versioned release |

## 6. Versions and releases

The only decision a release needs is whether it is a normal one or a big one.

| What happens | Number |
|---|---|
| Normal release | minor +1, patch back to 0: 0.2.0 → **0.3.0** |
| Big release | major +1: 0.9.0 → **1.0.0** |
| Fix release | patch +1: 0.4.0 → **0.4.1** |
| Each pull request merged into `develop` between releases | patch +1 on the latest release, for the `dev` build: **0.3.1, 0.3.2, …** |

`plugin/metadata.txt` holds the number of the latest release and changes once per release,
never on an ordinary merge. The git tags are the record everything else is worked out
from, by `scripts/version.py`.

A release is two pull requests:

1. **Prepare**, on `develop`:

   ```bash
   python scripts/prepare_release.py            # normal release
   python scripts/prepare_release.py --major    # big release
   python scripts/prepare_release.py --patch    # fix release
   python scripts/prepare_release.py --dry-run  # only show the number and the changelog
   ```

   It works out the next number from the latest tag, writes it into `version=` in
   `plugin/metadata.txt` with a `changelog=` entry listing the pull requests merged since
   the last release (the QGIS plugin manager shows it to users), freezes the
   documentation under that number (§7), commits on a `prepare/X.Y.Z` branch and opens
   its pull request into `develop`.
2. **Release**: once that is merged, open the pull request from `develop` into `master`:

   ```bash
   gh pr create --base master --head develop --title "chore(release): X.Y.Z" --body "Release X.Y.Z."
   ```

   It runs the full tests and `Release version`, which fails if `metadata.txt` does not hold
   the next minor, major or patch number after the latest tag, the mistake of skipping the prepare
   step. Merging it runs `release.yml`: the same check, the tag `vX.Y.Z` on the merge commit,
   the GitHub release with the plugin zip, and the changelog entry as its notes.

The `dev` pre-release is rebuilt on every merge into `develop`, numbered `X.Y.N`: X.Y of
the latest release and N its patch number plus the count of merges into `develop` since
it. GitHub merges a
pull request with a merge commit, so a release commit on `master` never enters
`develop`'s history; the count starts where `develop` and the tag meet, and nothing is
merged back from `master`. Between the prepare pull request and the release, `dev` builds
keep the previous release's numbers, so none of them outranks the release it leads to.
The number goes only into the zip, its name and the pre-release's title, never into the
repository. The QGIS plugin manager orders these numbers correctly (0.2.5 before 0.3.0,
0.2.10 after 0.2.9), so a tester on a `dev` build is offered the next release.

## 7. Documentation site

The site at <https://lniemi.github.io/spatial-orbatter/> is built from `develop` with
Docusaurus's versioned docs: the latest release is the default, the docs on `develop` are
**Next** in the version menu, with a banner saying they are unreleased.

- `website/docs/` is always the newest text, the *Next* version. Change it in the same
  pull request as the code it describes.
- The prepare step freezes it into `website/versioned_docs/version-X.Y.Z/` and keeps only
  that newest frozen copy.
- A correction to the released docs goes into its frozen folder and is public on the
  next merge, without a release.
- Screenshots in `website/static/` are shared between the versions. Those of the editor as
  it is are in `img/editor/`; `img/screens/` belongs to the 0.2.0 docs. In a page,
  `<Shot src="/img/editor/name.png" alt="Caption" />` frames one, captions it and opens it
  full size on a click.
- The look of the site, with its colours, type and the pieces the overview page is built
  from, is written down in `website/DESIGN.md`. Read it before changing the theme.

```bash
cd website
npm ci
npm start          # a live preview at http://localhost:3000/spatial-orbatter/ (the Next docs)
npm run build      # the whole site, both versions, in website/build
```

## 8. Repository settings

Set once by the repository owner on GitHub:

- Default branch: `develop`.
- Pages: source *GitHub Actions*; the `github-pages` environment allows deployments from
  `develop`.
- Branch protection on `develop` and `master`: a pull request before merging (no required
  approvals: GitHub does not let authors approve their own pull requests), required
  status checks `code-style`, `Tests`, `lint-title` and `Docs build`, plus `Release version`
  on `master`; "Require branches to be up to date" off, because it would make `develop`
  merge `master` back before every release; admins may bypass, as an escape hatch for
  a broken workflow.
- The `ci-full` label.
