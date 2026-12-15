# Release Checklist

This checklist defines the standard release process for Cognition patch, minor, and major releases.

Use this document before cutting any Git tag or GitHub release. The goal is to prove that the exact release commit is shippable before publication, especially for multi-arch container images.

## Release Principles

1. Never tag first and validate later.
2. Keep source release, Git tag, and published container images tied to the same commit.
3. Do not mutate an existing published tag to fix packaging mistakes. Cut a new patch release instead.
4. Release-critical fixes must land on `main` before release preparation begins.
5. Prefer a short-lived `release/vX.Y.Z` branch for release-only metadata updates.

## Release Branch

1. Start from `origin/main`, not a stale or divergent local branch.
2. Create a short-lived branch named `release/vX.Y.Z`.
3. Limit branch changes to release-scoped updates:
   - `server/version.py`
   - `CHANGELOG.md`
   - minimal `ROADMAP.md` updates when required
   - other release metadata only when necessary
4. Do not mix feature work, opportunistic refactors, or unrelated dependency churn into the release branch.

## Pre-Release Validation

Run these checks from the exact release branch commit:

```bash
uv run pytest tests/unit -v
uv run ruff check .
uv run mypy .
```

All three must pass before the release PR is merged.

### A2A v1 Conformance

The `a2a-conformance` job is required release evidence for Cognition's protocol
runtime. It runs the unchanged official A2A TCK revision pinned in
`.github/workflows/a2a-conformance.yml` against Cognition's deterministic
test-only fixture.

1. Ordinary PRs run the `MUST` suite. PRs from `release/*` run the full suite
   on GitHub's test merge. The fixture uses Python 3.12. Run the TCK with
   `uv sync --locked --python 3.15` in its own checkout and invoke its
   `.venv/bin/python run_tck.py` against the fixture.
2. The pre-release workflow must run the full suite for the exact candidate
   commit.
3. Review `COGNITION-EXPLANATION.md` in the uploaded evidence and record the
   reviewer, review date, and workflow URL in the release PR.
   - Confirm the archive identifies the intended commit, suite and upstream
     revision. Verify that the JSON-RPC result for `CORE-SEND-003` is `PASS`.
   - Review the manual verification list and untested requirements separately.
     Record any outstanding deployment checks. The score includes untested
     requirements and excludes skipped and manual checks.
   - Confirm every failed requirement has a documented Cognition assessment.
   - An `upstream-tck-defect` classification must identify the exact pinned TCK
     revision, explain why changing Cognition would violate the protocol, and
     link the upstream issue.
   - Do not release with an `unassessed-finding`; determine whether it is a
     Cognition gap or a verified external harness defect first.
4. Treat `SHOULD` and `MAY` findings as advisory follow-up unless a release
   explicitly declares that optional capability.
5. Keep exploratory production-agent runs separate from repeatable release reporting.
   Do not patch the TCK or add model/OAuth gateway dependencies to the
   deterministic fixture.

## Container Validation

Before tagging, prove the release commit can build all required container variants.

Required image targets:

1. App image `linux/amd64`
2. App image `linux/arm64`
3. Sandbox image `linux/amd64`
4. Sandbox image `linux/arm64`

At minimum, validate that:

1. `Dockerfile` builds on both target architectures.
2. `Dockerfile.sandbox` builds on both target architectures.
3. App and sandbox image build paths are independent.
4. Multi-arch manifest creation can succeed for app and sandbox images independently.

### Required Pre-Release Workflow

Run `.github/workflows/pre-release-images.yml` from the release branch before tagging.

Use temporary candidate tags such as `0.8.3-rc1` so the exact release commit exercises the real registry push and manifest creation path without mutating final semver tags.

That workflow must complete successfully for:

1. app `linux/amd64`
2. app `linux/arm64`
3. sandbox `linux/amd64`
4. sandbox `linux/arm64`
5. app candidate manifest creation
6. sandbox candidate manifest creation

## Release Workflow Expectations

For a release to be considered healthy, the release workflow must be able to complete these jobs successfully:

1. `test (3.11)`
2. `test (3.12)`
3. `build-amd64-app`
4. `build-amd64-sandbox`
5. `build-arm64-app`
6. `build-arm64-sandbox`
7. `merge-manifests-app`
8. `merge-manifests-sandbox`
9. `a2a-conformance`
10. `publish-a2a-conformance-evidence`

If one image family fails, the other should still be able to build independently. That behavior is required for release workflow hygiene.

## Release PR

Open a PR from `release/vX.Y.Z` to `main`.

The PR should include:

1. version bump
2. changelog entry
3. any required roadmap release metadata updates
4. validation output summary
5. A2A TCK evidence review: reviewer, date, workflow URL, applicable `MUST`
   result, and disposition of advisory findings

Recommended PR body sections:

1. Summary
2. Validation
3. Release notes or key fixes

## Tagging And Publishing

Only create the Git tag after:

1. the release PR is merged
2. the merge commit is confirmed on `origin/main`
3. validation is green
4. the pre-release image workflow has succeeded for the exact release commit
5. the release commit is the one intended for source and images

Then:

1. create tag `vX.Y.Z`
2. create GitHub release from that exact commit
3. monitor release workflow to completion

## Post-Release Verification

Verify all of the following:

1. GitHub release exists and points at the intended commit
2. release workflow completed successfully
3. app multi-arch manifest was published
4. sandbox multi-arch manifest was published
5. expected semver tags exist for both packages
6. no last-minute divergence exists between release notes and shipped code
7. `cognition-vX.Y.Z-a2a-v1-tck.zip` and its `.sha256` file are attached to
   the GitHub release
8. the archive contains the official reports, manifest, redacted fixture log,
   and Cognition explanation for the exact release commit

## Recovery Rule

If a release fails because of packaging, workflow, or container issues after the tag is published:

1. do not rebuild different code under the same release tag
2. land the fix on `main`
3. prepare a new patch release
4. cut `vX.Y.(Z+1)` from the corrected commit

This keeps source history, release notes, and container artifacts consistent.
