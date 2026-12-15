#!/usr/bin/env bash
# NO-OP since 2026-12-15 (schedule-health audit, HANDOFF item 92). This used to be the
# self-healing supervisor for the comps-accuracy verifier (2026-11-23), launching its own
# `verification_sweep.py --signal comps` on the same */5 cron cadence as
# supervise_verify_sweep_combined.sh. Both processes competed for verification_sweep.py's
# single global git-push lock (RUN_LOCK): a full-history gap analysis of
# logs/comps_verify_supervisor.log found ~85% of comps ticks since 2026-11-24 lost that
# race and were silently skipped, because the combined 13-signal process kept re-winning it.
#
# Fix: comps is now one of the signals inside supervise_verify_sweep_combined.sh's own
# SIGNALS list, so it runs in that same process with no lock race at all. This script is
# left in place (rather than removing the crontab entry) so cron has nothing to error on;
# it does nothing every time it fires. The crontab line calling this script is now vestigial
# and can be removed at the operator's convenience -- see HANDOFF.md item 92.
exit 0
