---
name: publishing
description: Coordinate a manifest-driven software release through the publish agent, the ATM teammate assigned the role in publisher.md. Use when preparing release preflight, publishing a release, retrying a failed publish channel, or diagnosing release workflow readiness in the current repository.
---

# Publishing

Use the publish agent (the teammate assigned the role in
[`publisher.md`](../../agents/publisher.md)) for production release work. Its
name does not matter. Each team has exactly one production publish agent. It
must be a named, full ATM teammate. Do not use an unnamed background agent and
do not create version-specific production identities. The shared
release-state policy is
[`ref/release-state-strategy.md`](ref/release-state-strategy.md); read it
before selecting a branch, preflight location, or publish action.

## Start the publish agent

1. Verify the required tools before delegation:

   ```bash
   command -v atm && atm --help
   command -v rmux && rmux --help
   ```

2. Confirm which teammate on the roster is the publish agent. Use that
   teammate, whatever its name. If the team has not said who holds the role, a
   teammate named `publisher` holds it; otherwise ask the coordinator. Only when
   the team has none, start one with either runtime, where `<publish-agent>` is
   the name your team chose:

   ```bash
   rmux claude <publish-agent> --team <team-name> --model <claude-model>
   rmux codex <publish-agent> --team <team-name> --model <codex-model>
   ```

   The launch must establish `ATM_TEAM=<team-name>` and
   `ATM_IDENTITY=<publish-agent>`. Assign the new teammate the role in
   `.claude/agents/publisher.md`. Evaluation runs must use a distinct, clearly
   non-production identity.

3. Send a rendered [`preflight.xml.j2`](preflight.xml.j2) or
   [`publish.xml.j2`](publish.xml.j2) assignment through ATM to the
   publish agent's own name. Require its immediate ACK, milestone status, and
   fenced JSON completion report. In these templates, `assignee="publisher"`
   names the role, not the teammate. The `run_by_agent` workflow input also
   names the role: always pass `publisher`.

## Channel publishers

The publish agent coordinates role-specific background channel
workers inside its own session. `release/publish-channel-contracts.toml`
defines their standard role and contract; [`ref/channel-contracts.md`](ref/channel-contracts.md)
defines its operating procedure. Do not launch them as ATM teammates or tmux
panes, and do not duplicate secret names, registry APIs, or account conventions
in a repository manifest.

Before delegation, the publish agent and each channel worker must read the concise
credential facts in [`ref/channel-contracts.md`](ref/channel-contracts.md).
Credentials are already configured; do not ask for them. `Release Preflight`
is authoritative.

- `crates-io-publisher` — crate name/version inquiry and partial crate retry
- `pypi-publisher` — normalized PyPI/TestPyPI inquiry and rehearsal
- `github-release-publisher` — immutable GitHub Release channel
- `homebrew-publisher`, `winget-publisher`, `scoop-publisher` — their matching
  manifest-declared destination only

Ask the publish agent whether `<name>` is available on a registry; it delegates a
role-specific background worker for the read-only inquiry. The response must distinguish
`apparently_available`, `taken`, and `indeterminate`; a lookup never reserves a
name. Publishing remains gated by the publish agent and Release Preflight.

## Durable evaluations

Run the applicable fresh-context evaluation after changing this skill,
`publisher.md`, the manifest helper, or release workflows. The durable cases
are [`evals/publisher-preflight.md`](evals/publisher-preflight.md) and
[`evals/publisher-recovery.md`](evals/publisher-recovery.md). They use
evaluation-only identities and must never create a production tag or publish.
Also run [`evals/channel-name-inquiry.md`](evals/channel-name-inquiry.md) after
changing a background channel-worker contract or registry inquiry helper.

## Operating rules

- Use the assignment's publishing manifest (normally
  `release/publish-artifacts.toml`) and `.github/scripts/release_artifacts.py` as the
  only repository-specific publish surface.
- Use the vendorable `release/publish-channel-contracts.toml` as the single
  shared channel contract and [`ref/channel-contracts.md`](ref/channel-contracts.md)
  for its operating procedure. Preflight obtains public version/name evidence
  for every declared crate and Python distribution before it authorizes
  publication.
- Complete readiness preflight before a `main` merge and final preflight on
  the exact `main` commit before publishing, as the shared policy requires.
- Under explicit assignment, the publish agent dispatches `release-candidate.yml` to
  establish `release-candidate-vX.Y.Z` from `develop` before creating the
  release branch. Do not create that tag locally. The final gate requires the
  candidate tag to be an ancestor of `main`, not that `main` and `develop`
  still have identical tips.
- Before each preflight, record the candidate-to-release diff and escalate
  non-trivial implementation or dependency changes to the named coordinator.
  Commits added to `develop` after the candidate cut do not delay the release.
- Treat all publish tokens as already-provisioned GitHub Actions secrets. Do
  not ask whether they exist, request them, inspect them, or substitute local
  credentials.
- Permit retry only for failed structured results. For a partial crates.io
  run, preserve the same tag and release ref; the idempotent manifest job skips
  live crates and retries only the missing crate set.
- Keep the publish agent accountable for the release and let it fan out only
  manifest-declared channel work to the matching role-specific background
  worker in its own session.
