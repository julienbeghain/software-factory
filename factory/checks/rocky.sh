#!/usr/bin/env bash
# rocky's checks. Exit 0 only when the branch is fit to review.
#
# The gate runs this script with a job's worktree as the working directory.
# It lives in the home repo, so a job branch cannot change the checks it is
# judged by. Keep it fast, deterministic and non-interactive: no watch modes,
# no prompts, nothing that rewrites tracked files. Same steps as CI
# (.github/workflows/ci.yml in rocky): `pnpm check` runs typecheck, tests, fallow.
set -euo pipefail

pnpm install --frozen-lockfile --prefer-offline
pnpm check
