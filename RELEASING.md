# Releasing Nexx Integration

Nexx Integration reaches Home Assistant boxes through HACS, which installs
GitHub releases of this repository.

## Channels

| You do | Boxes with "Show beta versions" on | All other boxes |
|---|---|---|
| Merge a PR to `main` | nothing | nothing |
| Push tag `vX.Y.Z-beta.N` (GitHub **pre-release**) | offered the update | nothing |
| Push tag `vX.Y.Z` (normal release) | offered the update | offered the update |

## Versions

`MAJOR.MINOR.PATCH`; a beta is `X.Y.Z-beta.N` where `X.Y.Z` is the stable
version it leads to: `1.6.8 < 1.7.0-beta.1 < 1.7.0-beta.2 < 1.7.0`. Any other
tag format fails the workflow.

The tag must equal `version` in `custom_components/nexx_integration/manifest.json`;
the workflow refuses a mismatch. Bump it in the PR (or a one-line PR of its own).

## Publishing

```bash
# merged PR set manifest.json "version": "1.7.0-beta.1"  (stable: "1.7.0")
git fetch origin main
git checkout --detach origin/main
git tag v1.7.0-beta.1
git push origin v1.7.0-beta.1
gh run list -L 1                      # watch the Release run
```

`.github/workflows/release.yml` checks the tag format and the manifest, then
creates the GitHub release: a pre-release for a beta, the latest release for a
stable version.

Publish a stable release from the commit that was tested as the last beta, with
the manifest bumped to the stable number.

## Testing a beta on a box

1. HACS → Nexx Integration → ⋮ → Redownload → turn on **Show beta versions** →
   pick the beta.
2. Restart Home Assistant.

Back to stable: same dialog, turn the switch off, pick the latest stable
version, restart.

## Hotfix while `main` holds untested work

```bash
git checkout -b release/1.6.x v1.6.8     # from the last stable tag
git cherry-pick <fix-commit>             # already merged to main
# bump manifest.json to 1.6.9, commit
git push origin release/1.6.x
git tag v1.6.9 && git push origin v1.6.9
```

## Rules

- Merging never releases; never push a tag as part of a merge.
- Betas only to test on a beta box; stable only when a release is asked for.
- Never delete or move a published tag: HACS may already have seen it. Fix
  forward with the next version.
- Installing needs the box owner's go-ahead (it needs an HA restart).
