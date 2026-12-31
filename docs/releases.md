<!-- SPDX-License-Identifier: MIT OR Apache-2.0 -->

# Releases and GitHub tags

How `silicon-hdl` versions are published under **[`rmems/silicon-hdl`](https://github.com/rmems/silicon-hdl)**.

## Rules

1. **SemVer** tags: `vMAJOR.MINOR.PATCH` (annotated tags preferred).
2. Every public release = **git tag on `main`** + **GitHub Release**
   (`gh release create vX.Y.Z --target main …`).
3. **`CHANGELOG.md`** is the human source of truth. When cutting a release, move items
   from `[Unreleased]` into a dated `## [x.y.z] - YYYY-MM-DD` section in the same
   change that creates the tag (or immediately before).
4. Tag only from **`main`** after the release PR is merged with free CI green
   (Verilator + Deduplication Guardian on that PR). Guardian is
   `pull_request`-only; Verilator also runs on `push` to `main`. Self-hosted
   **Vivado CI** also runs on `push` to `main` and publishes `vivado-ci-reports`
   (synth/sim/WNS only; no board flash).
5. Free-runner CI does **not** auto-publish tags. Optional later: a notes-only workflow
   trigger on tag push (not required for v0.y.z), for example:

   ```yaml
   on:
     push:
       tags:
         - 'v*'
   ```

   or `workflow_dispatch` for manual release-note jobs. Do not use free CI to mint tags.
   Cloud agents and bots do **not** push release tags or run `gh release create`.
6. Pre-1.0: use `v0.y.z` for milestones. **`v0.2.0`** is the F0+F1+F2 demo-complete
   cut ([#69](https://github.com/rmems/silicon-hdl/issues/69) — annotated tag + GitHub
   Release required, not optional). Annotated git tag `v0.1.0` already exists on
   `306498d` (2026-08-21, after bridge unit TBs / before N=16) with **no** GitHub
   Release; do not treat `v0.1.0` as demo-complete.

## Cutting a release (checklist)

Generic template — replace `vX.Y.Z` with the version in `CHANGELOG.md. See the
published v0.2.0 cut below for the scope of that release.

```bash
# 1. main is green; CHANGELOG has a version section for this cut
git checkout main && git pull --ff-only

# 2. Annotated tag
git tag -a vX.Y.Z -m "vX.Y.Z: <changelog title>"

# 3. Push tag and create GitHub Release
git push origin vX.Y.Z
gh release create vX.Y.Z --target main --title "vX.Y.Z" --notes-file - <<'EOF'
See CHANGELOG.md for details.
EOF
```

Or one shot with **GitHub-generated** release notes (`--generate-notes` summarizes
commits/PRs since the previous tag; it does **not** read `CHANGELOG.md`):

```bash
gh release create vX.Y.Z --target main --generate-notes
```

Paste or attach the matching `CHANGELOG.md` section separately when you want that
text as the release body.

## Published v0.2.0 cut

[GitHub Release v0.2.0](https://github.com/rmems/silicon-hdl/releases/tag/v0.2.0)
was published on 2026-12-17. The tag points to `d45163f`, the #69 changelog
merge on `main`. The changelog section dates the earlier demo snapshot at
`ba5d521` to 2026-09-14. The published revision includes the 16-neuron SoC, signed Q8.8
vectors, UART framing tests, and the recorded Phase C heartbeat smoke.
The physical UART host session remains pending under #54. STDP writeback
and AER routing landed after this release revision.

## What not to do

- Do not rewrite published release notes silently; ship a patch release if needed.
- Do not tag from feature branches.
- Do not auto-publish from free-runner CI or from a cloud agent.

## Wiki

GitHub wiki is **enabled** on `rmems/silicon-hdl`. Prefer in-repo `docs/` (including this
file) for durable process documentation; treat the wiki as optional narrative only.
Local personal shelf clones of the wiki are not part of the published process.
