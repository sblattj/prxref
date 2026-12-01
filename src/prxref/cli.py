"""prxref command-line interface.

Provides these subcommands:
  * ``review --pr-url URL`` — one-shot PR/MR review from a Bitbucket, GitHub,
    GitLab, Gitea/Forgejo, or Azure DevOps URL (Cloud or self-hosted).
  * ``serve [--port N] [--host H] [--config PATH]`` — webhook listener daemon.
    * ``eval run|score|compare|verdict|campaign|dashboard|mine`` — replay
      labelled cases, score the findings against the human labels, compare
      two scored runs, decide whether candidate runs beat baseline runs beyond
      their noise, run a campaign of repeated runs per rules arm, watch its
      progress, and mine a GitHub repo's merged PRs into a dataset
      (``prxref.evals``).
  * ``trace render FILE`` — a JSONL run trace to a standalone HTML view.
  * ``prompts export DIR [--force]`` — the packaged prompt templates, written
    to ``DIR`` as the starting point for a ``PRXREF_PROMPTS_DIR`` override.
  * ``config check [--config PATH | --no-config] [--format text|json]`` —
    validate the repository config file and the environment, and print every
    setting with the layer that supplied it (credentials only as set/unset).
  * ``learnings harvest --pr-url URL [--out FILE]`` — candidate
    ``PRXREF_LEARNINGS_FILE`` entries, one per prxref comment a reviewer
    closed as won't fix, printed as TOML for a human to edit and commit
    (prxref never writes them into the repository itself).
  * ``release-notes --since TAG [--until REV] [--repo DIR] (--pr-url-base URL
    | --repo-url URL) [--out FILE]``: markdown release notes for the PRs
    merged since a tag, grouped by conventional-commit category, each with an
    excerpt of prxref's summary comment (#45). Commits come from ``git log``
    in the local checkout; no LLM call, nothing posted. With
    ``PRXREF_RELEASE_NOTES_FILE`` set, ``serve`` also appends each merged
    PR, from any forge's merge webhook, to that ``Unreleased`` draft file.

``review``, ``eval run`` and ``config check`` read a repository config file
(#38): ``--config PATH``, else ``PRXREF_CONFIG_FILE``, else ``.prxref.toml``
in the working directory; ``--no-config`` (or ``off``) reads none. ``serve``
never discovers one: it reads only the file ``serve --config`` or
``PRXREF_CONFIG_FILE`` names. The run record's ``config_file`` stamps the
file's path, sha256 and keys, and is ``null`` without one.

``review`` takes four optional inputs besides the PR itself, and they
compose: ``--spec URL_OR_PATH`` (repeatable) grounds the review against specs
or tickets and replaces ``PRXREF_SPEC_SOURCES``; ``--rules-file PATH`` adds a
team review-rules file (``PRXREF_REVIEW_RULES``) that reaches every review
unit; ``--scoped-rules PATH`` (repeatable) adds path-scoped rules files and
directories and replaces ``PRXREF_SCOPED_RULES``, each file reaching only
the chunks its ``applies_to:`` globs match, and the sweep their union;
``--context-file PATH`` names the ticket the PR implements
(``PRXREF_TICKET_CONTEXT_FILE``), so each finding is marked in, out of, or
of unknown ticket scope. Each flag wins over its variable, and
``--rules-file ""`` / ``--scoped-rules ""`` / ``--context-file ""`` /
``--context-standards-globs ""`` turn the variable off for one run. The rules and ticket files are read before any
network call, so an unusable one is a configuration error. The webhook
daemon reads both kinds of rules file from its own environment, re-reading
them on every webhook, and never reads a ticket-context file.

``--prompts-dir DIR`` (``PRXREF_PROMPTS_DIR``) replaces the packaged
``worker.md``, ``systemic.md`` and ``summary.md`` prompt templates with the
ones in ``DIR``, the flag winning and ``--prompts-dir ""`` turning the
variable off for one run. The directory is loaded and validated before any
network call, so a bad one exits 2 naming its source; the webhook daemon
reads it from its own environment on every webhook. The run record's
``prompt_templates`` stamps each override's sha256.

``--review-depth standard|thorough`` (``PRXREF_REVIEW_DEPTH``) picks the
chunk worker prompt: ``standard`` (the default) is the packaged
``worker.md``; ``thorough`` adds maintainer-style reviewer suggestions,
trading precision for recall. A custom ``worker.md`` from ``--prompts-dir``
wins. The run record's ``review_depth`` names the depth used.

The replay flags review a pinned, reproducible input for evaluation:
``--base-sha`` / ``--head-sha`` a commit range in the ``--pr-url``
repository, ``--diff-file PATH`` a diff on disk (``--pr-url`` is then
optional, and no forge is contacted without it), and ``--no-threads`` hides
the PR's existing threads. Any replay flag makes the run a replay: it never
posts, and its run record gains a ``replay`` stamp. They are validated
before the URL is parsed, and a bad set exits 2 naming the flag. The webhook
daemon never replays.

``--repo-dir PATH`` names a local checkout of the repository at the PR head.
With ``PRXREF_REPO_CONTEXT`` at ``diff`` or ``repo``, repository context
reads files there (and, at ``repo``, lists them) instead of calling the
forge, so a ``--diff-file`` review gets repository context with no network.
Whatever ``PRXREF_REPO_CONTEXT`` says, a review with no forge file reader,
such as ``--diff-file`` without ``--pr-url``, also reads its chunk context
(dependency versions, definitions) there (issue #29); a forge that can read
files at the PR head is still preferred for chunk context.
It is not a replay flag: on its own it neither stops posting nor stamps
``replay``. The directory is checked before any network call, so a path that
is not an existing directory exits 2 naming ``--repo-dir``; it is checked and
passed even when ``PRXREF_REPO_CONTEXT`` is ``off``. The webhook daemon never
takes one.

A ``--pr-url`` replay also pins the PR's title and description by default
(issue #16): it shows the ones in force at a cutoff, which is ``--as-of
TIME`` when given, else the PR's first human review, else its head commit's
date. Reading that history is one call to the forge's history reader, made
before the review starts and not recorded in the run trace. A forge with no
history reader, a read that fails, or a history that does not reach the
cutoff keeps the current title and description and logs a WARNING, except
that an explicit ``--as-of`` on a forge with no history reader exits 2.
``--description-file PATH`` (that file's text) and ``--no-description`` (an
empty description) read no history and leave the title current. At most one
of the three flags may be given; each is CLI-only, with no environment
variable, and each makes the run a replay. The stamp's ``description``
(``pinned``, ``live``, ``file`` or ``none``), ``as_of`` and ``as_of_source``
record which title and description the review saw.

Non-blocking doctrine: ``review`` exits 0 on all review errors (empty diffs,
network failures, LLM timeouts, bad credentials), printing diagnostic notes to
stderr so a pipeline step never fails the build over an advisor's error. The one
exception is a configuration error — a required value missing, or one that is
malformed, out of range, or outside its key's allowed vocabulary — which is a
usage error rather than a review outcome and exits 2. Both kinds raise
``ConfigError`` and name whichever input supplied the offending value
(``--max-chunks`` when the flag was the source).

``PRXREF_FAIL_ON`` is the one opt-out of that doctrine. The default ``never``
is the doctrine itself: findings never move the exit code. ``error`` exits 1
when the completed review carries an active error-severity finding; ``any``
exits 1 on any active finding; and under either value a review that does not
complete also exits 1 — it crashes, or it ends with verdict ``Error`` (the
forge could not be read, the diff could not be parsed or chunked, or every
chunk review failed) or verdict ``Incomplete`` (some chunk reviews failed,
so the review only partially happened; issue #72) — because a gate that
silently passes on a broken run is
worse than none. An empty PR diff is not a failure: it is reviewed as
``Approved`` and exits 0. An unrecognized PR URL still exits 0 under every
value — nothing was reviewed, so there is no outcome to gate on. The webhook
daemon has no exit code and is unaffected by the knob.

``PRXREF_FAIL_ON_REGRESSION=on`` (#46) is a second, separate opt-in that
never changes ``PRXREF_FAIL_ON``: with ``PRXREF_HISTORY_FILE`` holding at
least 3 prior runs, a completed review whose active findings exceed the
rolling mean of the last 20 times ``1 + PRXREF_REGRESSION_TOLERANCE`` exits
1. The exit code is the higher of the two gates' codes. Each finished
``review`` appends one line to the history file (docs/history.md).

``PRXREF_DRY_RUN=1`` suppresses every write to the forge on both paths — the
one-shot review and the webhook daemon — and ``--no-post`` does the same for a
single invocation.

``--format {text,json}`` controls ``review``'s stdout shape. ``json`` (default
``text``) emits exactly one JSON object and nothing else on stdout. In text
mode, ``--no-post`` or ``-v`` additionally prints every active finding's
location, title, and body, followed by any dropped findings and their reason.
"""
from __future__ import annotations

import argparse
import codecs
import errno
import functools
import hashlib
import importlib
import json
import logging
import os
import re
import stat
import sys
import time
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import prxref
from prxref import ci_fallback, markers
from prxref import history as review_history
from prxref.config import (
    _DEFAULTS,
    _ENV_ONLY_REASONS,
    CONFIG_FILE_ENV,
    _display_path,
    find_config_file,
    load_config,
    load_config_with_sources,
    make_forge,
    read_config_file,
)
from prxref.costs import cost_label
from prxref.dashboard import observe_result as _dashboard_observe
from prxref.forges.base import detect_forge
from prxref.forges.replay import DescriptionPin, LocalDiffForge, ReplayForge, choose_cutoff, pin_status
from prxref.forges.repo_dir import RepoDir
from prxref.llm import ConfigError
from prxref.metadata_rules import MetadataRules
from prxref.metrics import observe_result as _metrics_observe
from prxref.notify import notify as _notify
from prxref.prompt_templates import export_prompt_templates, load_prompt_templates
from prxref.review_inputs import PathLoaders, load_path_inputs, load_prompts_dir, path_input_source
from prxref.rules import load_review_rules, load_scoped_rules
from prxref.text_inputs import check_readable_path, decode_text
from prxref.ticket import load_ticket_context
from prxref.triage import SCOPE_IN, SCOPE_OUT, normalize_scope
from prxref.viz import render_file

logger = logging.getLogger("prxref")


def _add_config_flags(parser: argparse.ArgumentParser) -> None:
    """Add the mutually exclusive ``--config PATH`` and ``--no-config`` (#38)."""
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help=(
            "repository config file to read instead of .prxref.toml in the "
            "working directory; wins over PRXREF_CONFIG_FILE, and 'off' reads none"
        ),
    )
    group.add_argument(
        "--no-config",
        action="store_true",
        help=(
            "read no repository config file: neither .prxref.toml nor the file "
            "PRXREF_CONFIG_FILE names"
        ),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prxref",
        description="Fast automated AI code review for Bitbucket, GitLab, GitHub, Gitea/Forgejo, and Azure DevOps.",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="print version and exit",
    )
    sub = parser.add_subparsers(dest="command")

    rev = sub.add_parser("review", help="review one PR/MR from its web URL")
    rev.add_argument(
        "--pr-url",
        default=None,
        help=(
            "full URL of the PR or MR on Bitbucket, GitHub, GitLab, "
            "Gitea/Forgejo (.../<owner>/<repo>/pulls/<n> on any host), or "
            "Azure DevOps (required unless --diff-file is given)"
        ),
    )
    rev.add_argument(
        "--no-post",
        action="store_true",
        help=(
            "dry run: do not post comments to the forge "
            "(PRXREF_DRY_RUN=1 does the same for every run, daemon included)"
        ),
    )
    rev.add_argument(
        "--max-chunks",
        type=int,
        default=None,
        help="override the maximum number of diff chunks to review",
    )
    rev.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="override the per-model request deadline in seconds",
    )
    rev.add_argument(
        "--spec",
        action="append",
        default=None,
        metavar="URL_OR_PATH",
        help=(
            "spec/ticket source to review against; repeatable "
            "(PRXREF_SPEC_SOURCES otherwise)"
        ),
    )
    rev.add_argument(
        "--evidence-file",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "execution evidence (a command, its exit code and output) a CI "
            "step, agent or script produced; repeatable; replaces "
            "PRXREF_EVIDENCE_FILES, and '' turns it off for this run"
        ),
    )
    rev.add_argument(
        "--rules-file",
        default=None,
        metavar="PATH",
        help=(
            "team review rules (Markdown/text) added to every review prompt; "
            "overrides PRXREF_REVIEW_RULES, and '' turns it off for this run; "
            "read it from a trusted checkout, never from the PR under review"
        ),
    )
    rev.add_argument(
        "--metadata-rules",
        default=None,
        metavar="PATH",
        help=(
            "PR-metadata rules file (TOML: branch_patterns, commit_reference, "
            "area_globs, max_areas_per_pr) checked without an LLM and reported "
            "as summary notes; 'on' uses the flat PRXREF_* keys instead; "
            "overrides PRXREF_METADATA_RULES, and '' or 'off' turns the checks "
            "off for this run"
        ),
    )
    rev.add_argument(
        "--scoped-rules",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "path-scoped team review rules: a rules file, or a directory of "
            "*.md rules files, each reaching only the chunks its applies_to: "
            "globs match; repeatable; replaces PRXREF_SCOPED_RULES, and '' "
            "turns it off for this run; read it from a trusted checkout, never "
            "from the PR under review"
        ),
    )
    rev.add_argument(
        "--context-file",
        default=None,
        metavar="PATH",
        help=(
            "ticket context (plain text/Markdown) the PR is meant to "
            "implement; findings get a scope of in/out/unknown against it; "
            "overrides PRXREF_TICKET_CONTEXT_FILE, and '' turns it off for "
            "this run"
        ),
    )
    rev.add_argument(
        "--prompts-dir",
        default=None,
        metavar="DIR",
        help=(
            "directory of worker.md, systemic.md and summary.md templates "
            "that replace the packaged prompts (start from 'prxref prompts "
            "export DIR'); overrides PRXREF_PROMPTS_DIR, and '' turns it off "
            "for this run; read it from a trusted checkout, never from the PR "
            "under review"
        ),
    )
    rev.add_argument(
        "--review-depth",
        choices=("standard", "thorough"),
        default=None,
        help=(
            "chunk worker prompt depth for this run (PRXREF_REVIEW_DEPTH does "
            "the same; standard is the default): thorough also asks for "
            "maintainer-style reviewer suggestions, finding more at lower "
            "precision; a custom worker.md from --prompts-dir wins"
        ),
    )
    rev.add_argument(
        "--base-sha",
        default=None,
        metavar="SHA",
        help=(
            "replay: review the range BASE...HEAD (merge-base diff, like the "
            "PR's own) in the --pr-url repository; needs --head-sha; implies "
            "no posting"
        ),
    )
    rev.add_argument(
        "--head-sha",
        default=None,
        metavar="SHA",
        help=(
            "replay: head commit of the pinned range; file context is read at "
            "this commit; needs --base-sha"
        ),
    )
    rev.add_argument(
        "--no-threads",
        action="store_true",
        help=(
            "replay: hide the PR's existing threads from the prompt and the "
            "thread-dedup passes; implies no posting"
        ),
    )
    rev.add_argument(
        "--diff-file",
        default=None,
        metavar="PATH",
        help=(
            "replay: review this unified diff (git diff or git format-patch "
            "output) instead of fetching one; --pr-url becomes optional; "
            "implies no posting"
        ),
    )
    rev.add_argument(
        "--repo-dir",
        default=None,
        metavar="PATH",
        help=(
            "a local checkout of the repository at the PR head; with "
            "PRXREF_REPO_CONTEXT=repo, repository context reads and lists "
            "files there instead of calling the forge; a review with no forge "
            "file reader, such as --diff-file without --pr-url, also reads its "
            "chunk context (dependency versions, definitions) there"
        ),
    )
    rev.add_argument(
        "--as-of",
        default=None,
        metavar="TIME",
        help=(
            "replay: show the PR's title and description as they were at TIME, "
            "an ISO-8601 time with a UTC offset (2026-05-01T09:30:00Z); needs "
            "--pr-url; excludes --description-file and --no-description; "
            "implies no posting"
        ),
    )
    rev.add_argument(
        "--description-file",
        default=None,
        metavar="PATH",
        help=(
            "replay: use this UTF-8 text file as the PR description; excludes "
            "--as-of and --no-description; implies no posting"
        ),
    )
    rev.add_argument(
        "--no-description",
        action="store_true",
        help=(
            "replay: review with an empty PR description; excludes --as-of "
            "and --description-file; implies no posting"
        ),
    )
    rev.add_argument(
        "--full-review",
        action="store_true",
        help="review every file even when PRXREF_INCREMENTAL=on",
    )
    rev.add_argument(
        "--ci-wiring",
        choices=("off", "on"),
        default=None,
        help=(
            "turn the CI wiring check (#66) on or off for this run "
            "(PRXREF_CI_WIRING does the same; on is the default): flag a "
            "check the PR adds — a verify/smoke/check script or flag, a "
            "file that gains a shebang, a test file outside the runner's "
            "default include — that no CI configuration file invokes"
        ),
    )
    rev.add_argument(
        "--ci-wiring-globs",
        default=None,
        metavar="GLOBS",
        help=(
            "comma-separated globs selecting the CI configuration files "
            "the CI wiring check reads (PRXREF_CI_WIRING_GLOBS; a set "
            "value replaces the built-in set)"
        ),
    )
    rev.add_argument(
        "--context-standards-globs",
        default=None,
        metavar="GLOBS",
        help=(
            "comma-separated globs selecting the repository's own standards "
            "documents (PRXREF_CONTEXT_STANDARDS_GLOBS; a set value replaces "
            "the built-in set, and '' or off reads no standards for this run)"
        ),
    )
    rev.add_argument(
        "--eval-pins",
        action="store_true",
        help=(
            "apply the settings prxref eval run pins (CI wiring check, "
            "routing probe, standards discovery and title ticket ids off), over the "
            "environment, the config file and any flag that sets them "
            "(PRXREF_EVAL_PINS=on does the same)"
        ),
    )
    rev.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="print timing, token, and findings breakdown to stdout",
    )
    rev.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help=(
            "output format for review results (default text); json emits "
            "exactly one JSON object on stdout"
        ),
    )
    rev.add_argument(
        "--trace-dir",
        default=None,
        help=(
            "directory for per-chunk prompt/response traces "
            "(chunk0.system.md, chunk0.response.json, ...; PRXREF_TRACE_DIR "
            "does the same for every run and this flag wins when both are set)"
        ),
    )
    _add_config_flags(rev)

    rp = sub.add_parser(
        "reply",
        help="answer due replies in a PR's review threads (#32, PRXREF_THREAD_REPLIES)",
    )
    rp.add_argument("--pr-url", required=True, help="PR/MR web URL (any supported forge)")
    _add_config_flags(rp)
    rp.add_argument(
        "--dry-run",
        action="store_true",
        help="make the model calls and print each answer, but post nothing",
    )

    srv = sub.add_parser("serve", help="run webhook listener daemon")
    srv.add_argument(
        "--port",
        type=int,
        default=8080,
        help="HTTP port to listen on (default 8080)",
    )
    srv.add_argument(
        "--host",
        default="0.0.0.0",
        help="bind address (default 0.0.0.0)",
    )
    srv.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help=(
            "repository config file for every webhook review; serve never reads "
            ".prxref.toml from its working directory, only this file or the one "
            "PRXREF_CONFIG_FILE names ('off' reads none)"
        ),
    )

    ev = sub.add_parser(
        "eval", help="replay labelled cases, score them, and compare runs"
    )
    ev_sub = ev.add_subparsers(dest="eval_command")
    eval_out = "./prxref-eval/"
    ev_run = ev_sub.add_parser(
        "run", help="replay every case and write one labelled run"
    )
    ev_run.add_argument(
        "--cases",
        required=True,
        metavar="PATH",
        help="the labelled cases: a cases.json file or a directory of case-*/ directories",
    )
    ev_run.add_argument(
        "--label",
        required=True,
        metavar="NAME",
        help=(
            "name of this run and of its directory under --out; an existing "
            "one is refused unless --resume is given"
        ),
    )
    ev_run.add_argument(
        "--out",
        default=eval_out,
        metavar="DIR",
        help=f"directory that holds the runs (default {eval_out})",
    )
    ev_run.add_argument(
        "--rules-file",
        default=None,
        metavar="PATH",
        help="team review rules for every case, as review --rules-file",
    )
    ev_run.add_argument(
        "--scoped-rules",
        action="append",
        default=None,
        metavar="PATH",
        help="path-scoped team review rules for every case, as review --scoped-rules; repeatable",
    )
    ev_run.add_argument(
        "--prompts-dir",
        default=None,
        metavar="DIR",
        help="prompt templates for every case, as review --prompts-dir",
    )
    ev_run.add_argument(
        "--resume",
        action="store_true",
        help="continue an existing --label run instead of refusing it",
    )
    _add_config_flags(ev_run)
    ev_score = ev_sub.add_parser(
        "score", help="grade a run against its human labels"
    )
    ev_score.add_argument(
        "--label",
        required=True,
        metavar="NAME",
        help="the run to score, under --out",
    )
    ev_score.add_argument(
        "--judge-model",
        default=None,
        metavar="MODEL",
        help=(
            "model that grades the labels without a must_match predicate, on "
            "the review's own LLM backend; required when any label lacks one"
        ),
    )
    ev_score.add_argument(
        "--precision",
        action="store_true",
        help=(
            "also grade the AI findings no label matched as valid, nit, invalid, "
            "duplicate or unverifiable, with --judge-model; adds strict and lenient precision"
        ),
    )
    ev_score.add_argument(
        "--out",
        default=eval_out,
        metavar="DIR",
        help=f"directory that holds the runs (default {eval_out})",
    )
    ev_cmp = ev_sub.add_parser(
        "compare", help="compare two scored runs, label by label"
    )
    ev_cmp.add_argument(
        "run_a", metavar="A", help="first run: a label under --out, or a run directory"
    )
    ev_cmp.add_argument(
        "run_b", metavar="B", help="second run: a label under --out, or a run directory"
    )
    ev_cmp.add_argument(
        "--out",
        default=eval_out,
        metavar="DIR",
        help=f"directory that holds the runs (default {eval_out})",
    )
    ev_verdict = ev_sub.add_parser(
        "verdict",
        help="decide whether candidate runs beat baseline runs by more than their noise",
    )
    ev_verdict.add_argument(
        "--baseline", nargs="+", required=True, metavar="RUN",
        help="scored runs of the current setup, repeats of one configuration: labels under --out or run directories",
    )
    ev_verdict.add_argument(
        "--candidate", nargs="+", required=True, metavar="RUN",
        help="scored runs of the setup to adopt, repeats of one configuration",
    )
    ev_verdict.add_argument(
        "--severity", metavar="SEV",
        help="gate on the recall of human labels of this severity, e.g. error (default: micro recall)",
    )
    ev_verdict.add_argument(
        "--out",
        default=eval_out,
        metavar="DIR",
        help=f"directory that holds the runs (default {eval_out})",
    )
    ev_verdict.add_argument(
        "--json", dest="json_path", metavar="PATH",
        help="also write the verdict as JSON (verdict.json) to PATH",
    )
    ev_campaign = ev_sub.add_parser(
        "campaign",
        help="run arms x repeats of eval run in parallel, resumably, and score every pass",
    )
    ev_campaign.add_argument(
        "--cases", required=True, metavar="PATH",
        help="the labelled cases: a cases.json file or a directory of case-*/ directories",
    )
    ev_campaign.add_argument(
        "--arms", required=True, metavar="TOML",
        help="arms.toml: one [[arm]] table per rules configuration to compare",
    )
    ev_campaign.add_argument(
        "--repeats", type=int, default=3, metavar="N", help="passes per arm (default 3)",
    )
    ev_campaign.add_argument(
        "--out", required=True, metavar="DIR",
        help="the campaign directory; a non-empty one is refused unless --resume is given",
    )
    ev_campaign.add_argument(
        "--prxref", default=None, metavar="VERSION|PATH",
        help="review with this prxref version (or local checkout), installed once with uv into DIR/envs/",
    )
    ev_campaign.add_argument(
        "--folds", type=int, default=1, metavar="K",
        help="folds for arms that mine rules leave-fold-out (default 1; mining needs at least 2)",
    )
    ev_campaign.add_argument(
        "--jobs", type=int, default=1, metavar="J", help="passes run at once (default 1)",
    )
    ev_campaign.add_argument(
        "--case-jobs", type=int, default=1, metavar="C",
        help="eval run subprocesses at once within one pass, each over a shard of the cases (default 1)",
    )
    ev_campaign.add_argument(
        "--judge-model", default=None, metavar="MODEL",
        help="model that scores labels without must_match and mines rules; enables precision grading",
    )
    ev_campaign.add_argument(
        "--severity", metavar="SEV",
        help="also report recall of the human labels of this severity, e.g. error",
    )
    ev_campaign.add_argument(
        "--resume", action="store_true",
        help="continue the campaign in --out: scored passes are kept, finished units are not re-run",
    )
    ev_campaign.add_argument(
        "--max-attempts", type=int, default=3, metavar="A",
        help="attempts per pass at units that failed or were rate limited (default 3)",
    )
    ev_dash = ev_sub.add_parser(
        "dashboard",
        help="show the live progress of a campaign directory as a table or a local web page",
    )
    ev_dash.add_argument(
        "--campaign", required=True, metavar="DIR",
        help="the campaign output directory (holds progress.json and logs/)",
    )
    ev_dash.add_argument(
        "--host", default="127.0.0.1", metavar="HOST",
        help="address to bind (default 127.0.0.1; a non-loopback host exposes the log tails)",
    )
    ev_dash.add_argument(
        "--port", type=int, default=8765, metavar="PORT",
        help="port to listen on (default 8765; 0 picks a free one)",
    )
    ev_dash.add_argument(
        "--once", action="store_true",
        help="print one plain-text status table and exit instead of serving",
    )
    ev_dash.add_argument(
        "--tail", type=int, default=20, metavar="N",
        help="log lines shown per pass (default 20)",
    )
    ev_mine = ev_sub.add_parser(
        "mine",
        help="build an eval dataset from a GitHub repo's merged PRs, with human review comments as labels",
    )
    ev_mine.add_argument(
        "--repo", metavar="OWNER/NAME", help="the GitHub repository to mine (required unless --rehash)",
    )
    ev_mine.add_argument(
        "--out", default=None, metavar="DIR",
        help="new or empty directory for cases.json, mine.json and severity-review.md (required unless --rehash)",
    )
    ev_mine.add_argument(
        "--host", default="github.com", metavar="HOST",
        help="GitHub host, a GitHub Enterprise Server host included (default github.com)",
    )
    ev_mine.add_argument(
        "--since", default=None, metavar="YYYY-MM-DD", help="only PRs merged on or after this date",
    )
    ev_mine.add_argument(
        "--until", default=None, metavar="YYYY-MM-DD",
        help="only PRs merged on or before this date (inclusive); candidates then come from GitHub search",
    )
    ev_mine.add_argument(
        "--pr", default=None, metavar="N[,N...]",
        help="mine exactly these PR numbers (merged ones only); cannot be combined with --since or --until",
    )
    ev_mine.add_argument(
        "--reviewers", default="any", choices=("any", "maintainers"),
        help="maintainers: only comments by an OWNER, MEMBER or COLLABORATOR count as labels (default any)",
    )
    ev_mine.add_argument(
        "--prs", type=int, default=50, metavar="N",
        help="the N most recently merged PRs that qualify (default 50)",
    )
    ev_mine.add_argument(
        "--judge-model", default=None, metavar="MODEL",
        help="model that drafts each label's severity on the review's LLM backend (default: every label is warning)",
    )
    ev_mine.add_argument(
        "--min-comments", type=int, default=1, metavar="K",
        help="a PR needs at least K qualifying human review comments (default 1)",
    )
    ev_mine.add_argument(
        "--rehash", default=None, metavar="DIR",
        help="recompute cases_sha256 in DIR/mine.json after editing cases.json; refuses while a label is unconfirmed",
    )
    ev_mine.add_argument(
        "--allow-unconfirmed", action="store_true",
        help="with --rehash, accept labels whose severity is still unconfirmed",
    )

    tr = sub.add_parser("trace", help="work with a JSONL run trace")
    tr_sub = tr.add_subparsers(dest="trace_command")
    tr_render = tr_sub.add_parser(
        "render", help="render a run trace to a standalone HTML pipeline view"
    )
    tr_render.add_argument("trace_file", help="path to the JSONL trace to render")
    tr_render.add_argument(
        "-o", "--out",
        help="output HTML path (default: the trace path with an .html suffix)",
    )

    pr = sub.add_parser("prompts", help="work with the overridable prompt templates")
    pr_sub = pr.add_subparsers(dest="prompts_command")
    pr_export = pr_sub.add_parser(
        "export",
        help="write the packaged worker, systemic and summary templates to DIR as an override starting point",
    )
    pr_export.add_argument(
        "prompts_export_dir", metavar="DIR", help="directory to write into (created when missing)"
    )
    pr_export.add_argument(
        "--force",
        action="store_true",
        help="overwrite templates already in DIR (without it, an existing one is refused and nothing is written)",
    )

    lr = sub.add_parser("learnings", help="work with the team learnings file (PRXREF_LEARNINGS_FILE)")
    lr_sub = lr.add_subparsers(dest="learnings_command")
    lr_harvest = lr_sub.add_parser(
        "harvest",
        help=(
            "print candidate learnings, as TOML, for each prxref comment on the PR "
            "that a reviewer closed as won't fix"
        ),
    )
    lr_harvest.add_argument("--pr-url", required=True, help="the pull/merge request to read threads from")
    lr_harvest.add_argument(
        "--out", help="write the TOML to FILE instead of stdout (an existing FILE is replaced)",
    )

    rn = sub.add_parser(
        "release-notes",
        help=(
            "print release notes, grouped by conventional-commit category, for the PRs "
            "merged since a tag (read from git log and prxref's summaries; nothing is posted)"
        ),
    )
    rn.add_argument("--since", required=True, help="tag or revision the notes start after")
    rn.add_argument("--until", default="HEAD", help="revision the notes end at (default HEAD)")
    rn.add_argument("--repo", default=".", help="local git checkout to read commits from (default .)")
    rn_url = rn.add_mutually_exclusive_group(required=True)
    rn_url.add_argument(
        "--pr-url-base",
        help="pull request URL up to its number, e.g. https://github.com/OWNER/REPO/pull/",
    )
    rn_url.add_argument(
        "--repo-url",
        help=(
            "repository web URL; the PR URL shape is derived for github.com, gitlab.com, "
            "bitbucket.org, codeberg.org, Bitbucket Server and Azure DevOps"
        ),
    )
    rn.add_argument("--out", help="write the markdown to FILE instead of stdout (an existing FILE is replaced)")

    cf = sub.add_parser(
        "config", help="check the repository config file (.prxref.toml) and the settings in force",
    )
    cf_sub = cf.add_subparsers(dest="config_command")
    cf_check = cf_sub.add_parser(
        "check",
        help=(
            "validate the config file review would read (.prxref.toml or "
            "PRXREF_CONFIG_FILE) and the environment, and print every setting with its source"
        ),
    )
    _add_config_flags(cf_check)
    cf_check.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="output format (default text); json emits exactly one JSON object on stdout",
    )

    gate = sub.add_parser("gate", help="run or operate the sdlc review gate (GitHub App, #102)")
    gate_sub = gate.add_subparsers(dest="gate_command")
    g_serve = gate_sub.add_parser("serve", help="receiver + worker + watchdog in one process")
    g_serve.add_argument("--env-file", required=True, help="mode-0600 KEY=VALUE file with the gate settings")
    g_serve.add_argument("--host", default="127.0.0.1")
    g_serve.add_argument("--port", type=int, default=8787)
    for action, text in (("pause", "stop dequeuing (webhooks still queue)"),
                         ("resume", "resume dequeuing"),
                         ("status", "queue depth, lease, last publish, last auth failure, recent generations")):
        p = gate_sub.add_parser(action, help=text)
        p.add_argument("--env-file", required=True)
    g_manifest = gate_sub.add_parser("render-manifest", help="print the GitHub App manifest JSON")
    g_manifest.add_argument("--webhook-url", required=True)
    g_render = gate_sub.add_parser("render-ruleset", help="print the sdlc-review ruleset JSON")
    g_render.add_argument("--integration-id", type=int, required=True)
    g_apply = gate_sub.add_parser("apply-ruleset", help="create/replace the ruleset via gh api")
    g_apply.add_argument("--repo", required=True)
    g_apply.add_argument("--integration-id", type=int, required=True)
    g_apply.add_argument("--diff", action="store_true", help="print the drift and exit 1 if any; change nothing")
    return parser


def _fmt_counts(result: Any) -> str:
    if not isinstance(result, dict):
        return "-"
    active = result.get("findings_active")
    if not isinstance(active, list):
        return "-"
    sev: dict[str, int] = {}
    for f in active:
        sev[getattr(f, "severity", "?")] = sev.get(getattr(f, "severity", "?"), 0) + 1
    items = [f"{k}={v}" for k, v in sorted(sev.items())]
    return " ".join(items) if items else "0"


def _fmt_tokens(result: Any) -> str:
    if not isinstance(result, dict):
        return "0+0"
    tokens = result.get("tokens")
    if isinstance(tokens, dict):
        return f"{tokens.get('input', 0)}+{tokens.get('output', 0)}"
    inp = result.get("input_tokens", 0)
    out = result.get("output_tokens", 0)
    return f"{inp}+{out}"


def _fmt_cost(result: Any) -> str:
    """Render the run's cost for the ``-v`` line.

    ``costs.cost_label`` of the record's ``cost_usd``, ``cost_estimated`` and
    ``cost_api_equivalent`` (``$0.0007``, ``$0.0007 (API-equivalent)`` for a
    claude-cli-priced run, ``~$0.0007 (est.)``, or ``cost unknown`` for
    ``None``), and ``-`` when the result carries no ``cost_usd`` key at all.
    An absent key means nothing measured the cost; ``None`` means it was
    measured and no source could price it. The two are different claims, so
    they print differently.
    """
    if not isinstance(result, dict) or "cost_usd" not in result:
        return "-"
    return cost_label(
        result.get("cost_usd"), result.get("cost_estimated") is True,
        api_equivalent=result.get("cost_api_equivalent") is True,
    )


def _dash(value: Any, width: int | None = None) -> str:
    if value is None or value == "":
        return "-"
    text = str(value)
    return text[:width] if width else text


def _scope_counts(result: dict) -> tuple[int, int, int]:
    active = result.get("findings_active")
    scopes = [normalize_scope(getattr(f, "scope", None)) for f in active] if isinstance(active, list) else []
    n_in = scopes.count(SCOPE_IN)
    n_out = scopes.count(SCOPE_OUT)
    return n_in, n_out, len(scopes) - n_in - n_out


def _history_lines(hist: dict[str, Any]) -> list[str]:
    """The text-mode lines of a run's ``history`` record (#46).

    ``history: appended to <file> (<n> prior runs, mean <m>)`` or
    ``history: not appended (<reason>)``; ``history: <error>`` for a read or
    write failure; the posted trend line when there is one, without its
    blockquote marker; and ``regression gate: <reason>`` when the gate is on.
    """
    mean = hist.get("mean")
    mean_text = "-" if mean is None else f"{mean:g}"
    if hist.get("written"):
        lines = [
            f"history: appended to {hist.get('file')} "
            f"({hist.get('prior_runs')} prior runs, mean {mean_text})"
        ]
    else:
        lines = [f"history: not appended ({hist.get('reason') or hist.get('error') or 'unknown'})"]
    for key in ("read_error", "error"):
        if hist.get(key):
            lines.append(f"history: {hist[key]}")
    trend = hist.get("trend")
    if trend:
        lines.append(f"history: {str(trend).removeprefix('> ')}")
    gate = hist.get("regression")
    if isinstance(gate, dict) and gate.get("enabled"):
        threshold = gate.get("threshold")
        limit = "" if threshold is None else f", limit {threshold:g}"
        lines.append(f"regression gate: {gate.get('reason')}{limit}")
    return lines


def _print_summary(
    result: Any,
    elapsed_s: float,
    *,
    verbose: bool,
    out=None,
) -> None:
    """Print the text-mode summary of one review.

    Always printed: ``verdict:``; ``coverage:`` when a chunk failed, then
    ``not reviewed:`` naming each failed chunk's files (and the cross-file
    sweep when it failed) and a ``hint:`` when a failure was a deadline;
    ``chunks:`` when a chunk ran over the token budget or a file was placed
    past the chunk cap (:func:`_chunk_pressure_line`); ``size advisory:``
    when the PR-size advisory fired; one ``pr metadata:`` line naming each
    PR-metadata violation (#70; the checks are summary notes, never
    findings); ``replay:`` when the run was a
    replay, so a replay can never be read as a live review; and, with
    ``PRXREF_HISTORY_FILE`` set, the ``history:`` lines of
    :func:`_history_lines` (#46).
    The ``replay:`` line carries the stamp as ``key=value`` pairs, ending in
    ``description=<status>`` and, when a cutoff was chosen,
    `` as_of=<time> (<source>)``.
    Under ``-v`` it adds the finding counts, the ``elapsed/tokens/cost`` line,
    and one line for each configured input: ``rules:``, ``scoped rules:``
    (the number of scoped rules files, then ``<path>=<sha256 prefix>`` for
    each in load order, then ``cap=<per-unit cap>``), ``prompts:`` (the
    directory, then ``<name>=<sha256 prefix>`` for each overridden template
    in name order), ``ticket:`` (with the active findings' scope counts),
    ``spec:``, ``evidence:`` (the evidence files and items, #69) and
    ``repo context:`` (the repository-context level, reader,
    listing, read count, read cap and entry totals; see
    :func:`_repo_context_line`). ``result`` may be partial, or not a dict at
    all; a missing or ``None`` record prints nothing, so ``repo context:``
    is absent while ``PRXREF_REPO_CONTEXT`` is ``off``.
    """
    target = sys.stdout if out is None else out
    record = result if isinstance(result, dict) else {}
    verdict = result.get("verdict") if isinstance(result, dict) else result
    print(f"verdict: {verdict if verdict is not None else 'done'}", file=target)
    failed = record.get("chunks_failed", 0)
    if failed:
        reviewed = record.get("chunks_reviewed", 0)
        print(f"coverage: {reviewed}/{reviewed + failed} chunks reviewed", file=target)
        units = record.get("failed_chunks")
        units = [u for u in units if isinstance(u, dict)] if isinstance(units, list) else []
        files = [p for u in units for p in (u.get("files") or [])]
        if files:
            print(f"not reviewed: {', '.join(files)}", file=target)
        if any(u.get("kind") == "sweep" for u in units):
            print("not reviewed: cross-file sweep", file=target)
        if any("timeout" in str(u.get("error", "")).lower() for u in units):
            print("hint: a review unit hit the model deadline; raise --timeout or PRXREF_LLM_TIMEOUT", file=target)
    chunks_line = _chunk_pressure_line(record)
    if chunks_line:
        print(chunks_line, file=target)
    size = record.get("size_advisory")
    if isinstance(size, dict) and size.get("message"):
        print(f"size advisory: {size['message']}", file=target)
    metadata = record.get("metadata_rules")
    violations = metadata.get("violations") if isinstance(metadata, dict) else None
    for note in violations if isinstance(violations, list) else []:
        if isinstance(note, dict) and note.get("title"):
            print(f"pr metadata: {note['title']}", file=target)
    replay = record.get("replay")
    if isinstance(replay, dict):
        as_of = replay.get("as_of")
        cutoff = f" as_of={as_of} ({_dash(replay.get('as_of_source'))})" if as_of else ""
        print(
            f"replay: base={_dash(replay.get('base_sha'), 12)} head={_dash(replay.get('head_sha'), 12)} "
            f"threads={_dash(replay.get('threads'))} diff_file={_dash(replay.get('diff_file'))} "
            f"description={_dash(replay.get('description'))}{cutoff}",
            file=target,
        )
    hist = record.get("history")
    if isinstance(hist, dict):
        for line in _history_lines(hist):
            print(line, file=target)
    if not verbose:
        return
    dropped = record.get("findings_dropped", [])
    dropped = len(dropped) if isinstance(dropped, list) else 0
    print(f"counts: {_fmt_counts(result)} (dropped: {dropped})", file=target)
    print(f"elapsed: {elapsed_s:.1f}s tokens: {_fmt_tokens(result)} cost: {_fmt_cost(result)}", file=target)
    rules = record.get("review_rules")
    if isinstance(rules, dict):
        truncated = f" (truncated at {_dash(rules.get('max_chars'))})" if rules.get("truncated") else ""
        print(
            f"rules: {_dash(rules.get('path'))} sha256={_dash(rules.get('sha256'), 12)} "
            f"chars={_dash(rules.get('chars'))}{truncated}",
            file=target,
        )
    scoped = record.get("scoped_rules")
    if isinstance(scoped, dict):
        files = scoped.get("files")
        files = [info if isinstance(info, dict) else {} for info in files] if isinstance(files, list) else []
        stamps = "".join(f" {_dash(info.get('path'))}={_dash(info.get('sha256'), 12)}" for info in files)
        print(f"scoped rules: {len(files)} file(s){stamps} cap={_dash(scoped.get('max_chars'))}", file=target)
    prompts = record.get("prompt_templates")
    if isinstance(prompts, dict):
        templates = prompts.get("templates")
        templates = templates if isinstance(templates, dict) else {}
        stamps = "".join(
            f" {name}={_dash(info.get('sha256') if isinstance(info, dict) else None, 12)}"
            for name, info in sorted(templates.items())
        )
        print(f"prompts: {_dash(prompts.get('dir'))}{stamps}", file=target)
    ticket = record.get("ticket_context")
    if isinstance(ticket, dict):
        truncated = " truncated" if ticket.get("truncated") else ""
        n_in, n_out, n_unknown = _scope_counts(record)
        print(
            f"ticket: {_dash(ticket.get('path'))} sha256={_dash(ticket.get('sha256'), 12)} "
            f"chars={_dash(ticket.get('chars'))}{truncated} in={n_in} out={n_out} unknown={n_unknown}",
            file=target,
        )
    spec = record.get("spec_grounding")
    if isinstance(spec, dict):
        print(
            f"spec: {_dash(spec.get('ok'))}/{_dash(spec.get('sources'))} source(s) ok, "
            f"{_dash(spec.get('constraints'))} constraint(s)",
            file=target,
        )
    evidence = record.get("evidence")
    if isinstance(evidence, dict):
        files = evidence.get("files")
        files = files if isinstance(files, list) else []
        print(
            f"evidence: {len(files)} file(s), {_dash(evidence.get('items'))} item(s)",
            file=target,
        )
    repo = record.get("repo_context")
    if isinstance(repo, dict):
        print(_repo_context_line(repo), file=target)


def _chunk_pressure_line(record: dict) -> str | None:
    """Render the text-mode ``chunks:`` line, or ``None`` when there is nothing to say.

    ``chunks: <n> over the <budget>-token budget (largest ~<tokens>)`` when
    ``chunks_over_budget`` is above 0, and ``<n> file(s) placed past the
    chunk cap; raise PRXREF_MAX_CHUNKS, PRXREF_CHUNK_MAX_FILES or PRXREF_CHUNK_TOKEN_BUDGET`` when
    ``overflow_files`` is, joined by `` · `` when both are. ``None`` when
    both are 0 or missing, so a normal run prints no new line.
    """
    over = record.get("chunks_over_budget")
    overflow = record.get("overflow_files")
    over = over if isinstance(over, int) and not isinstance(over, bool) else 0
    overflow = overflow if isinstance(overflow, int) and not isinstance(overflow, bool) else 0
    if over <= 0 and overflow <= 0:
        return None
    parts = []
    if over > 0:
        parts.append(
            f"{over} over the {_dash(record.get('chunk_token_budget'))}-token budget "
            f"(largest ~{_dash(record.get('largest_chunk_tokens'))})"
        )
    if overflow > 0:
        noun = "file" if overflow == 1 else "files"
        parts.append(
            f"{overflow} {noun} placed past the chunk cap; "
            "raise PRXREF_MAX_CHUNKS, PRXREF_CHUNK_MAX_FILES or PRXREF_CHUNK_TOKEN_BUDGET"
        )
    return "chunks: " + " · ".join(parts)


def _repo_context_line(repo: dict) -> str:
    """Render the ``-v`` summary line for a ``repo_context`` run-record value.

    ``repo context: mode=<mode> reader=<reader> listing=<paths>
    reads=<reads> max_reads=<max_reads> max_chunk_reads=<max_chunk_reads>
    cap_hit=<no|chunk|run|chunk+run> entries=<n> omitted=<n>`` on one line.
    ``reads`` counts every repository-context fetch, PR diff files
    included, so it is not a fraction of ``max_reads``, which caps only
    the reads of other paths. ``cap_hit`` names the read cap that refused
    a read: ``chunk`` for a chunk's own cap (``chunk_read_cap_hit``),
    ``run`` for the run's cap (``run_read_cap_hit``), ``chunk+run`` for
    both. ``listing`` is the
    listed path count, suffixed ``(partial)`` when the listing is
    incomplete, or ``-`` without one; ``entries`` and ``omitted`` are summed
    over every chunk row of ``units`` and are 0 when ``units`` is ``None``.
    A missing value prints ``-``.
    """
    listing = repo.get("listing")
    if isinstance(listing, dict):
        partial = "(partial)" if listing.get("complete") is False else ""
        listed = f"{_dash(listing.get('paths'))}{partial}"
    else:
        listed = "-"
    units = repo.get("units")
    chunks = units.get("chunks") if isinstance(units, dict) else None
    rows = [row for row in chunks if isinstance(row, dict)] if isinstance(chunks, list) else []
    entries = sum(len(row["entries"]) for row in rows if isinstance(row.get("entries"), list))
    omitted = sum(row["omitted"] for row in rows if isinstance(row.get("omitted"), int))
    hit = [name for name in ("chunk", "run") if repo.get(f"{name}_read_cap_hit")]
    cap_hit = "+".join(hit) or "no"
    return (
        f"repo context: mode={_dash(repo.get('mode'))} reader={_dash(repo.get('reader'))} "
        f"listing={listed} reads={_dash(repo.get('reads'))} max_reads={_dash(repo.get('max_reads'))} "
        f"max_chunk_reads={_dash(repo.get('max_chunk_reads'))} cap_hit={cap_hit} "
        f"entries={entries} omitted={omitted}"
    )


def _fmt_finding_line(f: Any) -> str:
    """Render one active finding as ``<severity> <file>:<line> <title> (confidence 0.NN)``.

    A finding the ticket judged gains `` [scope: in]`` or `` [scope: out]``
    after the frozen prefix; ``unknown`` (always the case without a ticket)
    adds nothing. A finding that names a rule then gains `` [rule: <rule>]``,
    after any scope tag. Only a run with finding grouping on, or with the
    per-rule cap active (a review rules file loaded), keeps a rule (the
    orchestrator resets every rule to ``None`` otherwise), so with both off
    the line is unchanged.
    """
    severity = getattr(f, "severity", None) or ""
    location = f"{getattr(f, 'file', '')}:{getattr(f, 'line', 0)}"
    title = getattr(f, "title", None) or ""
    confidence = getattr(f, "confidence", None) or 0.0
    line = f"{severity} {location} {title} (confidence {confidence:.2f})"
    scope = getattr(f, "scope", None)
    if scope in (SCOPE_IN, SCOPE_OUT):
        line = f"{line} [scope: {scope}]"
    rule = getattr(f, "rule", None)
    if rule:
        line = f"{line} [rule: {rule}]"
    return line


def _fmt_indented_body(body: str) -> str:
    """Indent every line of a finding's body by two spaces."""
    return "\n".join(f"  {line}" for line in (body or "").splitlines())


def _fmt_dropped_line(f: Any) -> str:
    """Render one dropped finding as ``  <file>:<line> <title> -- <drop_reason>``."""
    location = f"{getattr(f, 'file', '')}:{getattr(f, 'line', 0)}"
    title = getattr(f, "title", None) or ""
    reason = getattr(f, "drop_reason", None) or ""
    return f"  {location} {title} -- {reason}"


def _print_findings(result: Any, *, out=None) -> None:
    """Print each active finding's body, then any dropped findings and why.

    Text-mode only, gated by the caller on ``--no-post`` or ``-v``: the
    frozen CLI contract (issue 08) makes finding bodies reachable from stdout
    without importing ``prxref.cli._run_review`` directly.
    """
    target = sys.stdout if out is None else out
    if not isinstance(result, dict):
        return
    for f in result.get("findings_active") or []:
        print(_fmt_finding_line(f), file=target)
        body = _fmt_indented_body(getattr(f, "body", None))
        if body:
            print(body, file=target)
    dropped = result.get("findings_dropped") or []
    if dropped:
        print("dropped:", file=target)
        for f in dropped:
            print(_fmt_dropped_line(f), file=target)


def _finding_json(f: Any, *, drop_reason: str | None) -> dict:
    """Build one JSON finding row explicitly (``Finding`` is a dataclass, not
    JSON-serializable by default).

    ``scope`` is the finding's position relative to the ticket context
    (``in``, ``out`` or ``unknown``); a finding object without the attribute
    reports ``unknown``.

    ``rule``, ``suggestion``, ``suggestion_end_line`` and ``locations`` follow
    ``scope`` and are always present. ``rule`` is the rule the finding names,
    or ``null`` (never ``""``) when it names none, which is every finding of a
    run with finding grouping off and the per-rule cap inactive.
    ``suggestion`` is the finding's validated replacement text (``""``
    deletes its lines), or ``null`` when it carries none, which is every
    finding of a run with suggestions off; ``suggestion_end_line`` is the last
    line it replaces (``0`` meaning ``line`` alone), and ``0`` whenever
    ``suggestion`` is ``null``.
    ``locations`` is set only on the representative of a grouped finding, or
    on the best finding the per-rule cap kept for a rule, whose locations can
    span files: a list of ``{"file": ..., "line": ...}`` objects for the
    other locations it stands for, never including the row's own ``file``
    and ``line``. A group representative's list is its ``Also at:``
    paragraph, in the same order; the cap's best lists its own group's
    locations and every folded finding's, sorted by file then line, of which
    its ``Also at:`` names the first five. It is ``null`` on every other
    row, a member row dropped as ``grouped into <file>:<line>`` or ``rule
    cap exceeded (max <n>): listed at <file>:<line>`` included (that row
    still carries its own ``rule``). A finding object without ``rule`` or
    ``locations`` reports ``null`` for it, and one without ``suggestion``
    reports ``null`` and ``0``.

    ``anchor_unverified`` follows ``locations`` and is always present
    (issue #74): ``true`` on a model finding whose quoted evidence the
    anchor-snap pass could not locate — no snippet parseable while
    file-level, a snippet the head file does not hold, or an ambiguous
    multi-match — with its confidence unchanged. ``false`` on
    every other row, and on a finding object without the attribute.

    ``id``, ``anchor_block`` and ``id_reused_from`` follow
    ``anchor_unverified`` and are always present (issue #71): the
    finding's stable id, its enclosing anchor block, and where a reused
    id came from. All three are ``null`` on every row of a run with
    stable ids off, and on a finding object without the attribute; a
    finding whose id a loaded verdict store holds refuted still carries
    its id on the dropped row.

    ``agreement`` and ``passes_ok`` (issue #143) follow only on a row of a
    stability-mode run (``PRXREF_STABILITY_PASSES`` above 1): the passes that
    raised the finding and the passes of its chunk that did not fail. A
    default run's rows have neither key.
    """
    locations = getattr(f, "locations", None) or ()
    suggestion = getattr(f, "suggestion", None)
    row = {
        "file": f.file,
        "line": f.line,
        "severity": f.severity,
        "confidence": f.confidence,
        "scope": getattr(f, "scope", "unknown"),
        "diff_line": getattr(f, "diff_line", None) or None,
        "rule": getattr(f, "rule", None) or None,
        "suggestion": suggestion,
        "suggestion_end_line": getattr(f, "suggestion_end_line", 0) if suggestion is not None else 0,
        "locations": [{"file": path, "line": line} for path, line in locations] or None,
        "anchor_unverified": bool(getattr(f, "anchor_unverified", False)),
        "id": getattr(f, "id", None) or None,
        "anchor_block": getattr(f, "anchor_block", None) or None,
        "id_reused_from": getattr(f, "id_reused_from", None) or None,
        "title": f.title,
        "body": f.body,
        "drop_reason": drop_reason,
    }
    if getattr(f, "agreement", 0) > 0:
        row["agreement"] = f.agreement
        row["passes_ok"] = f.passes_ok
    return row


def _build_json_result(result: Any) -> dict:
    """Build the single JSON payload for ``--format json``.

    Key order: ``verdict``, ``findings``, ``chunk_count``, ``chunks_reviewed``,
    ``chunks_failed``, ``failed_chunks`` (a partial run only, see below),
    ``chunks_over_budget``, ``largest_chunk_tokens``,
    ``overflow_files``, ``chunk_token_budget``, ``elapsed_ms``,
    ``input_tokens``, ``output_tokens``,
    ``cost_usd``, ``cost_estimated``, ``posted``, ``review_rules``,
    ``ticket_context``, ``spec_grounding``, ``size_advisory``,
    ``prompt_templates``, ``scoped_rules``, ``rule_counts``,
    ``rule_scope_cleared``, ``repo_context``, ``parse_retries``,
    ``context_followup``, ``error_verification``, ``suggestions``,
    ``incremental``, ``ci_wiring``,
    ``evidence``, ``stable_ids``, ``degraded``, ``metadata_rules``,
    ``config_file``, ``review_depth``, ``learnings``, ``describe``,
    ``eval_pins``, then ``sampling`` and
    ``replay`` when present. ``review_depth`` is the ``PRXREF_REVIEW_DEPTH``
    value the run used (``"standard"`` or ``"thorough"``), ``null`` only
    when the result carries none. ``learnings`` is the learnings-file record
    (#33), ``null`` when no ``PRXREF_LEARNINGS_FILE`` was loaded.
    ``describe`` is the PR auto-description record (#37), ``null`` when
    ``PRXREF_DESCRIBE`` is ``off``; otherwise ``{mode, written, reason,
    head, labels_mode, labels_applied, labels_reason, error}``.
    ``eval_pins`` (#137) is the pinned mapping a ``--eval-pins`` or
    ``PRXREF_EVAL_PINS=on`` run applied, ``null`` when the pins were off.
    ``history`` (#46) is the record of :func:`_history_record`, ``null``
    whenever ``PRXREF_HISTORY_FILE`` is empty or the run is not a
    ``prxref review``.
    ``failed_chunks`` (issue #72) sits right after ``chunks_failed`` —
    ``[]`` when every unit completed, ``null`` in an error-shaped result.

    Tolerates an error-shaped or partial result (a dict missing keys, as an
    incomplete or failed run may return): every always-present key defaults
    to ``None`` and ``findings`` defaults to ``[]`` rather than raising. The
    run-record keys new in 0.14 (``cost_usd`` through ``size_advisory``),
    0.15's ``prompt_templates``, ``scoped_rules`` and ``rule_counts``,
    0.16's ``repo_context`` and 0.17's ``parse_retries`` are always emitted
    and are ``null`` when their feature is off (``rule_counts`` whenever the
    per-rule cap did not run, ``rule_scope_cleared`` whenever the loaded
    rules files declare no section scope and no label was cleared for its
    claim category — 0.29's rule-applicability check
    (#75) — otherwise the count of rule labels it cleared, ``repo_context`` whenever
    ``PRXREF_REPO_CONTEXT`` is ``off``, ``parse_retries`` whenever
    ``PRXREF_LLM_PARSE_RETRIES`` is ``0``; otherwise it is the run's total
    of parse retries over every chunk and the sweep, ``0`` when none ran),
    and so is 0.18's ``context_followup`` (``null`` whenever
    ``PRXREF_CONTEXT_FOLLOWUP`` is ``off``; otherwise the follow-up record
    of :func:`prxref.orchestrator.orchestrate_review`), and so is
    ``error_verification`` (#126: ``null`` whenever ``PRXREF_VERIFY_ERRORS``
    is ``off`` or the run ended before the passes; otherwise the
    verification record of :func:`prxref.verify.verify_errors`), and so is
    ``suggestions`` (#30: ``null`` whenever ``PRXREF_SUGGESTIONS`` is
    ``off``; otherwise ``{"kept", "cleared"}`` over the active findings),
    and so is ``incremental`` (#34: ``null`` whenever ``PRXREF_INCREMENTAL``
    is ``off``; otherwise ``{"mode", "reason",
    "since_sha", "files_total", "files_reviewed", "marker_sha"}``), and so
    is ``ci_wiring`` (#66: ``null`` whenever ``PRXREF_CI_WIRING`` is
    ``off``; otherwise ``{candidates, ci_files, picked_up_default,
    triggered}`` from :func:`prxref.ci_wiring.ci_wiring_findings`, or
    ``{"triggered": false, "reason": ...}`` when the run had no reader or
    the stage failed), and so is ``vuln_scan`` (#36: never ``null`` on a
    review run; ``{status, reason, manifests, queried, advisories, posted,
    capped, unpinned}``, ``status`` ``"off"`` whenever ``PRXREF_VULN_SCAN``
    is ``off``, ``"ok"`` when OSV.dev answered, ``"skipped"`` with a
    ``reason`` when it could not be reached), and so is
    ``evidence`` (#69: ``null`` whenever no evidence file is configured;
    otherwise ``{files, items, matched_chunks, max_chars}`` — the paths as
    configured, the item count, how many chunk prompts matched items rode,
    and the per-unit character budget; never the evidence text), and so
    is ``stable_ids`` (#71: ``null`` only on a summary-only or error
    run, which exits before the id pass; otherwise ``{assigned,
    reused_from_verdict, reused_from_thread, collisions}`` over every
    finding of the run), and so
    is ``degraded`` (#48: ``null`` when every attempted post succeeded or
    nothing was posted; otherwise ``{"cause", "failed", "fallback",
    "annotations"}`` and, when a review unit failed, a ``chunks`` list of
    ``{"index", "files", "error"}`` rows — ``cause`` is ``"partial"``
    there unless a blocked write makes it ``"permission"`` — and, when a
    review unit was answered by a model outside
    ``PRXREF_LLM_REQUIRE_MODELS`` (#138), a ``models`` list of ``{"unit",
    "index", "files", "model", "requested_model"}`` rows with ``cause``
    ``"model"`` unless a blocked write makes it ``"permission"`` — see
    :func:`_emit_fallback`), and so is
    ``config_file`` (#38: ``null`` when the run read no repository config
    file; otherwise ``{"path", "sha256", "keys"}``, see
    :func:`_config_file_stamp`), and so is
    ``metadata_rules`` (#70: ``null`` whenever ``PRXREF_METADATA_RULES`` is
    ``off``; otherwise ``{branch_pattern, commit_reference, area_globs,
    violations}``, each check ``pass``, ``fail`` or ``skipped: <reason>``
    from :func:`prxref.metadata_rules.run_metadata_checks`, and
    ``violations`` one ``{check, title, detail}`` row per violation — the
    violations are summary notes, never ``findings`` rows);
    ``cost_usd`` is also ``null`` when no source could price the run, never
    ``0``. Every ``findings`` row, active or dropped, carries 0.15's ``rule``
    and ``locations`` the same way (see :func:`_finding_json`).
    ``sampling``, ``stability`` and ``replay`` are forwarded only when the
    result already carries them. ``replay`` is on replay runs only, so a
    normal run's payload has no ``replay`` key at all. ``stability`` (#143) is
    on runs with ``PRXREF_STABILITY_PASSES`` above 1 only: ``{passes,
    min_agree, seeds, findings_per_pass, dropped}``, and each row of
    ``findings`` then also carries ``agreement`` and ``passes_ok`` (see
    :func:`_finding_json`). ``default_branch_check`` (#146) is forwarded the
    same way, and only on runs with ``PRXREF_DEFAULT_BRANCH_CHECK=on`` (the
    default).
    """
    if not isinstance(result, dict):
        result = {}
    findings = [
        _finding_json(f, drop_reason=None) for f in result.get("findings_active") or []
    ]
    findings.extend(
        _finding_json(f, drop_reason=getattr(f, "drop_reason", None))
        for f in result.get("findings_dropped") or []
    )
    payload = {
        "verdict": result.get("verdict"),
        "findings": findings,
        "chunk_count": result.get("chunk_count"),
        "chunks_reviewed": result.get("chunks_reviewed"),
        "chunks_failed": result.get("chunks_failed"),
        "failed_chunks": result.get("failed_chunks"),
        "chunks_over_budget": result.get("chunks_over_budget"),
        "largest_chunk_tokens": result.get("largest_chunk_tokens"),
        "overflow_files": result.get("overflow_files"),
        "chunk_token_budget": result.get("chunk_token_budget"),
        "elapsed_ms": result.get("elapsed_ms"),
        "input_tokens": result.get("input_tokens"),
        "output_tokens": result.get("output_tokens"),
        "cost_usd": result.get("cost_usd"),
        "cost_estimated": result.get("cost_estimated"),
        "posted": result.get("posted"),
        "review_rules": result.get("review_rules"),
        "ticket_context": result.get("ticket_context"),
        "spec_grounding": result.get("spec_grounding"),
        "size_advisory": result.get("size_advisory"),
        "prompt_templates": result.get("prompt_templates"),
        "scoped_rules": result.get("scoped_rules"),
        "rule_counts": result.get("rule_counts"),
        "rule_scope_cleared": result.get("rule_scope_cleared"),
        "repo_context": result.get("repo_context"),
        "parse_retries": result.get("parse_retries"),
        "context_followup": result.get("context_followup"),
        "error_verification": result.get("error_verification"),
        "removal_claims": result.get("removal_claims"),
        "suggestions": result.get("suggestions"),
        "incremental": result.get("incremental"),
        "ci_wiring": result.get("ci_wiring"),
        "vuln_scan": result.get("vuln_scan"),
        "evidence": result.get("evidence"),
        "stable_ids": result.get("stable_ids"),
        "degraded": result.get("degraded"),
        "metadata_rules": result.get("metadata_rules"),
        "config_file": result.get("config_file"),
        "review_depth": result.get("review_depth"),
        "learnings": result.get("learnings"),
        "describe": result.get("describe"),
        "eval_pins": result.get("eval_pins"),
        "history": result.get("history"),
    }
    if "sampling" in result:
        payload["sampling"] = result["sampling"]
    if "stability" in result:
        payload["stability"] = result["stability"]
    if "default_branch_check" in result:
        payload["default_branch_check"] = result["default_branch_check"]
    if "replay" in result:
        payload["replay"] = result["replay"]
    return payload


_FULL_SHA_RE = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?")


@dataclass(frozen=True)
class _ReplayRequest:
    """The validated replay flags of one ``review`` run (issue #65).

    ``base_sha`` / ``head_sha`` are both full, lowercased SHAs or both
    ``None``. ``diff_file`` is the path exactly as the operator typed it, and
    ``diff_text`` is that file's text once ``_run_review`` has read it
    (``None`` until then, and without ``--diff-file``).

    The description fields (issue #16) hold at most one choice, because
    ``--as-of``, ``--description-file`` and ``--no-description`` are mutually
    exclusive. ``as_of`` is the ``--as-of`` time as a timezone-aware UTC
    ``datetime``. ``description_file`` is the path as typed, and
    ``description_text`` is its decoded text once ``_run_review`` has read it
    (``None`` until then, and without ``--description-file``).
    ``no_description`` is ``--no-description``.
    """

    base_sha: str | None = None
    head_sha: str | None = None
    no_threads: bool = False
    diff_file: str | None = None
    diff_text: str | None = None
    as_of: datetime | None = None
    description_file: str | None = None
    description_text: str | None = None
    no_description: bool = False

    def stamp(self, *, has_forge: bool, pin: Any = None) -> dict[str, Any]:
        """The run record's ``replay`` stamp: seven keys, in a fixed order, all present.

        ``threads`` is ``"hidden"`` whenever the PR's threads were not
        consulted: under ``--no-threads``, or with no forge at all
        (``--diff-file`` without ``--pr-url``).

        ``description``, ``as_of`` and ``as_of_source`` (issue #16) say which
        title and description the review saw. ``pin`` is the replay forge's
        :class:`~prxref.forges.replay.DescriptionPin`, and its status, cutoff
        and cutoff source are copied as they are. ``as_of`` is written as a
        UTC ISO-8601 time ending in ``Z``, with the fraction of a second only
        when there is one, so ``--as-of`` given that value picks the same
        cutoff. Anything else as ``pin`` (``None``, as from a
        :class:`~prxref.forges.replay.LocalDiffForge`) is read from the
        flags: ``"file"`` under ``--description-file``, ``"none"`` under
        ``--no-description``, else ``"file"`` without a forge (the diff
        file supplies the description) and ``"live"`` with one; ``as_of``
        and ``as_of_source`` are then ``None``. There is no title key: the
        title is pinned exactly when the description is.
        """
        if isinstance(pin, DescriptionPin):
            description, as_of, as_of_source = pin.status, _iso_z(pin.as_of), pin.as_of_source
        else:
            description, as_of, as_of_source = self._flag_description(has_forge=has_forge), None, None
        return {
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "threads": "hidden" if self.no_threads or not has_forge else "shown",
            "diff_file": self.diff_file,
            "description": description,
            "as_of": as_of,
            "as_of_source": as_of_source,
        }

    def _flag_description(self, *, has_forge: bool) -> str:
        if self.description_file is not None:
            return "file"
        if self.no_description:
            return "none"
        return "live" if has_forge else "file"


def _iso_z(value: datetime | None) -> str | None:
    """``value`` (timezone-aware) as a UTC ISO-8601 string ending in ``Z``; ``None`` stays ``None``.

    Whole seconds print as ``YYYY-MM-DDTHH:MM:SSZ``; a fraction of a second
    is kept (``.ffffff``) rather than floored, so the string names the same
    instant.
    """
    if value is None:
        return None
    return value.astimezone(UTC).replace(tzinfo=None).isoformat() + "Z"


def _resolve_replay(
    url: str | None,
    *,
    base_sha: str | None = None,
    head_sha: str | None = None,
    no_threads: bool = False,
    diff_file: str | None = None,
    as_of: str | None = None,
    description_file: str | None = None,
    no_description: bool = False,
) -> _ReplayRequest | None:
    """Validate the replay flags; ``None`` means a normal, non-replay run.

    Pure: it reads nothing and calls nothing. ``_run_review`` calls it first,
    before ``detect_forge``, so a bad set of replay flags exits 2 even next
    to an unrecognised URL. A flag counts as given whenever it is not
    ``None`` (``--no-description`` whenever it is true), so an empty value
    is validated rather than ignored.

    The checks run in this order, each a ``ConfigError`` naming its flag:
    no ``--pr-url`` and no ``--diff-file``; only one of ``--base-sha`` /
    ``--head-sha``; either one not a full 40- or 64-character hex SHA; the
    two naming the same commit (compared lowercased); a range without
    ``--pr-url`` to resolve it in; two or more of ``--as-of``,
    ``--description-file`` and ``--no-description``, naming every one
    given; an ``--as-of`` that :func:`_parse_as_of` refuses; and an
    ``--as-of`` without ``--pr-url``, whose history it reads. Whether the
    forge can fetch the range is only known once it exists, so
    ``_run_review`` checks that.
    """
    if url is None and diff_file is None:
        raise ConfigError("--pr-url: required unless --diff-file is given")
    if (base_sha is None) != (head_sha is None):
        only = "--base-sha" if head_sha is None else "--head-sha"
        raise ConfigError(f"--base-sha/--head-sha: must be given together (got only {only})")
    if base_sha is not None and head_sha is not None:
        for flag, value in (("--base-sha", base_sha), ("--head-sha", head_sha)):
            if not _FULL_SHA_RE.fullmatch(value):
                raise ConfigError(
                    f"{flag}: must be a full 40- or 64-character hex commit SHA, "
                    f"got {value!r} (resolve it with git rev-parse)"
                )
        base_sha, head_sha = base_sha.lower(), head_sha.lower()
        if base_sha == head_sha:
            raise ConfigError("--base-sha/--head-sha: must name two different commits")
        if url is None:
            raise ConfigError(
                "--base-sha/--head-sha: need --pr-url (the range is resolved in "
                "that PR's repository)"
            )
    chosen = [
        flag for flag, given in (
            ("--as-of", as_of is not None),
            ("--description-file", description_file is not None),
            ("--no-description", bool(no_description)),
        ) if given
    ]
    if len(chosen) > 1:
        raise ConfigError(
            f"{'/'.join(chosen)}: cannot be combined (give at most one of "
            "--as-of, --description-file and --no-description)"
        )
    cutoff = _parse_as_of(as_of) if as_of is not None else None
    if cutoff is not None and url is None:
        raise ConfigError(
            "--as-of: needs --pr-url (the description history is read from "
            "that PR)"
        )
    if head_sha is None and not no_threads and diff_file is None and not chosen:
        return None
    return _ReplayRequest(
        base_sha=base_sha, head_sha=head_sha, no_threads=bool(no_threads),
        diff_file=diff_file, as_of=cutoff, description_file=description_file,
        no_description=bool(no_description),
    )


def _parse_as_of(value: str) -> datetime:
    """Parse ``--as-of`` into a timezone-aware UTC ``datetime``; refusals are a ``ConfigError``.

    The value is ISO-8601 as :meth:`datetime.fromisoformat` reads it, and it
    must carry a UTC offset (``Z`` or ``+02:00``). A date alone
    (``2026-05-01``) and a time without an offset are refused rather than
    read in this machine's time zone or at an assumed hour, because either
    guess would move the cutoff with the host running the replay. A time
    whose UTC equivalent falls outside ``datetime``'s range is refused too.
    """
    try:
        day = date.fromisoformat(value)
    except ValueError:
        pass
    else:
        raise ConfigError(
            f"--as-of: {value!r} is a date without a time; give a time with a "
            f"UTC offset, such as '{day.isoformat()}T00:00:00Z'"
        )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ConfigError(
            "--as-of: must be an ISO-8601 time with a UTC offset, such as "
            f"'2026-05-01T09:30:00Z', got {value!r}"
        ) from None
    if parsed.utcoffset() is None:
        raise ConfigError(
            f"--as-of: {value!r} has no UTC offset; add one, such as 'Z' for "
            "UTC or '+02:00'"
        )
    try:
        return parsed.astimezone(UTC)
    except (OverflowError, ValueError):
        raise ConfigError(f"--as-of: {value!r} is out of range in UTC") from None


def _read_diff_file(path: str) -> str:
    """Read the ``--diff-file`` text; a file that cannot be read is a ``ConfigError``.

    The message is ``--diff-file: cannot read '<path>': <strerror>``, which
    covers a missing file and a directory alike. Undecodable bytes are
    replaced, not refused, because the diff is review input rather than
    configuration. A blank file is not a configuration error either: the
    replay forge raises on it, and the run ends as an ``Error`` run (exit 0,
    or 1 under ``PRXREF_FAIL_ON=error`` or ``any``).
    """
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ConfigError(
            f"--diff-file: cannot read {path!r}: {exc.strerror or exc}"
        ) from exc


def _read_description_file(path: str) -> str:
    """Read the ``--description-file`` text; every failure is a ``ConfigError`` naming the flag.

    The file is configuration, not review input, so it is read as the rules
    file is: through :func:`prxref.text_inputs.check_readable_path` (a path
    under the working directory that symlinks out of it is refused, and so
    is anything but a regular file), then decoded strictly by
    :func:`prxref.text_inputs.decode_text` (a leading BOM dropped, CRLF and
    CR folded to LF). A missing, unreadable or non-regular file, invalid
    UTF-8 and NUL bytes each raise. A blank file is not an error: it is an
    empty description.
    """
    try:
        resolved = check_readable_path(path, confine=True)
        with open(resolved, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise OSError(errno.EINVAL, "not a regular file", path)
            raw = fh.read()
    except OSError as exc:
        raise ConfigError(
            f"--description-file: cannot read {path!r}: {exc.strerror or exc}"
        ) from exc
    try:
        text = decode_text(raw)
    except UnicodeDecodeError as exc:
        offset = exc.start + (len(codecs.BOM_UTF8) if raw.startswith(codecs.BOM_UTF8) else 0)
        raise ConfigError(
            f"--description-file: {path!r} is not UTF-8 text ({exc.reason} at byte {offset})"
        ) from exc
    if "\x00" in text:
        raise ConfigError(
            f"--description-file: {path!r} contains NUL bytes; expected Markdown or plain text"
        )
    return text


_CURRENT_DESCRIPTION = "replay shows the PR's CURRENT title and description"


def _replay_forge(forge: Any, ref: Any, replay: _ReplayRequest) -> ReplayForge:
    """Wrap the ``--pr-url`` forge in a :class:`ReplayForge` for this replay.

    A pinned range that has to be fetched (no ``--diff-file``) needs the
    forge's optional ``get_compare_diff``; without it this raises the
    ``ConfigError`` naming ``--base-sha/--head-sha`` (exit 2) before any
    network call. An explicit ``--as-of`` needs the forge's optional
    ``get_pr_history`` the same way, and without it raises the
    ``ConfigError`` naming ``--as-of``. Two combinations are allowed but
    logged as a WARNING, because each leaks the PR's present into a replay:
    pinned SHAs without ``--no-threads`` still show the PR's current
    threads, and a ``--diff-file`` without ``--head-sha`` reads file context
    at the PR's current head.

    Then the PR's title and description are resolved (issue #16), and the
    returned forge's ``description_pin`` records the outcome
    (:class:`prxref.forges.replay.DescriptionPin`). ``--description-file``
    and ``--no-description`` fix the description (``file``, ``none``) and
    read no history. Otherwise pinning is on: this reads the forge's
    ``get_pr_history`` once, at ``--head-sha`` when one is given, and picks
    the cutoff: ``--as-of``, else the first human review, else the head
    commit's date. When the history holds the description in force at the
    cutoff, the forge shows that title and description (``pinned``), with
    no further network call. Every other outcome shows the PR's current
    title and description (``live``) and logs a WARNING saying why: a forge
    with no ``get_pr_history``, a history read that raises (401/403,
    transport), a history with no cutoff to offer, or one that does not
    reach the cutoff (incomplete, or that version deleted). The pin carries
    the cutoff and its source whenever one was chosen, a ``live`` one
    included.
    """
    if (
        replay.head_sha is not None
        and replay.diff_text is None
        and getattr(forge, "get_compare_diff", None) is None
    ):
        raise ConfigError(
            f"--base-sha/--head-sha: the {ref.forge} forge cannot fetch a "
            "pinned commit range"
        )
    if replay.as_of is not None and getattr(forge, "get_pr_history", None) is None:
        raise ConfigError(
            f"--as-of: the {ref.forge} forge cannot read a pull request's "
            "description history"
        )
    if replay.head_sha is not None and not replay.no_threads:
        logger.warning(
            "replay at pinned SHAs still shows the PR's CURRENT threads to the "
            "prompt and the dedup passes; add --no-threads for a blind replay"
        )
    if replay.diff_file is not None and replay.head_sha is None:
        logger.warning(
            "--diff-file with --pr-url and no --head-sha: file context is read "
            "at the PR's current head, which may not match the file"
        )
    pin_kwargs, pin = _resolve_description(forge, ref, replay)
    return ReplayForge(
        forge, base_sha=replay.base_sha, head_sha=replay.head_sha,
        hide_threads=replay.no_threads, diff_text=replay.diff_text,
        description_pin=pin, **pin_kwargs,
    )


def _resolve_description(
    forge: Any, ref: Any, replay: _ReplayRequest,
) -> tuple[dict[str, Any], DescriptionPin]:
    """Resolve a ``--pr-url`` replay's title and description for :func:`_replay_forge`.

    Returns the ``ReplayForge`` keyword arguments that apply it (a fixed
    ``description``, or the ``history`` and ``cutoff`` to pin with, which
    are passed only when the status is ``pinned``, so a ``live`` resolution
    leaves ``get_pr`` untouched) and the :class:`DescriptionPin`. The
    ``--as-of`` configuration error is raised by the caller, before its
    warnings.
    """
    if replay.description_file is not None:
        return {"description": replay.description_text}, DescriptionPin("file", None, None)
    if replay.no_description:
        return {"description": ""}, DescriptionPin("none", None, None)
    getter = getattr(forge, "get_pr_history", None)
    if getter is None:
        logger.warning(
            "%s: the %s forge cannot read a pull request's description history",
            _CURRENT_DESCRIPTION, ref.forge,
        )
        return {}, DescriptionPin("live", None, None)
    history = None
    try:
        history = getter(ref, head_sha=replay.head_sha)
    except Exception as exc:  # noqa: BLE001 - a failed history read falls back to the live text
        logger.warning(
            "%s: reading its description history failed (%s: %s)",
            _CURRENT_DESCRIPTION, type(exc).__name__, exc,
        )
    chosen = choose_cutoff(replay.as_of, history)
    if chosen is None:
        if history is not None:
            logger.warning(
                "%s: its history has no first human review and no head commit "
                "date to pin them to (give --as-of to choose the time)",
                _CURRENT_DESCRIPTION,
            )
        return {}, DescriptionPin("live", None, None)
    cutoff, source = chosen
    if history is None:
        return {}, DescriptionPin("live", cutoff, source)
    if pin_status(history, cutoff) == "live":
        logger.warning(
            "%s: its description history does not reach the %s cutoff %s "
            "(it is incomplete, or the version then in force was deleted)",
            _CURRENT_DESCRIPTION, source, cutoff.isoformat(),
        )
        return {}, DescriptionPin("live", cutoff, source)
    return {"history": history, "cutoff": cutoff}, DescriptionPin("pinned", cutoff, source)


def _load_prompts_dir(path: str | None, *, source: str) -> Any:
    """:func:`prxref.review_inputs.load_prompts_dir` with this module's ``load_prompt_templates``."""
    return load_prompts_dir(path, source=source, loader=load_prompt_templates)


def _path_loaders() -> PathLoaders:
    """The loaders this module imported, looked up now, for :func:`load_path_inputs`."""
    return PathLoaders(
        review_rules=load_review_rules,
        scoped_rules=load_scoped_rules,
        ticket_context=load_ticket_context,
        prompt_templates=load_prompt_templates,
    )


def _metadata_rule_kwargs(cfg: dict[str, Any], loaded: MetadataRules | None) -> dict[str, Any]:
    """The five PR-metadata arguments of ``orchestrate_review`` (#70).

    ``loaded`` is the rules file :func:`load_path_inputs` read, or ``None``.
    A rules file turns the checks on with its own four settings; otherwise
    ``metadata_rules = "on"`` (the back-compat alias) runs them from the
    flat config keys, and any other switch value (``off``, ``""``) runs
    none. The orchestrator therefore only ever sees ``on`` or ``off``.
    """
    if loaded is not None:
        return {
            "metadata_rules": "on",
            "branch_patterns": list(loaded.branch_patterns),
            "commit_reference": loaded.commit_reference,
            "area_globs": list(loaded.area_globs),
            "max_areas_per_pr": loaded.max_areas_per_pr,
        }
    return {
        "metadata_rules": "on" if cfg["metadata_rules"].strip() == "on" else "off",
        "branch_patterns": cfg["branch_patterns"],
        "commit_reference": cfg["commit_reference"],
        "area_globs": cfg["area_globs"],
        "max_areas_per_pr": cfg["max_areas_per_pr"],
    }


def _open_repo_dir(path: str | None) -> RepoDir | None:
    """Open ``--repo-dir`` as a :class:`~prxref.forges.repo_dir.RepoDir`, or ``None`` when it is not given.

    ``_run_review`` calls it before any network call, so a path that is not
    an existing directory raises ``ConfigError`` naming ``--repo-dir`` and
    exits 2. A blank path is refused the same way: the flag has no variable
    for ``""`` to turn off, and a blank path would otherwise resolve to the
    working directory.
    """
    if path is None:
        return None
    if not path.strip():
        raise ConfigError(f"--repo-dir: no such directory {path!r}")
    try:
        return RepoDir(path)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"--repo-dir: no such directory {path!r}") from exc


def _standards_globs_arg(raw: str | None) -> list[str] | None:
    """Parse ``--context-standards-globs``: unset is ``None``, ``''``/``off`` is ``[]``."""
    if raw is None:
        return None
    if raw.strip() == "off":
        return []
    return [g.strip() for g in raw.split(",") if g.strip()]


def _run_review(
    url: str | None,
    *,
    post: bool = True,
    max_chunks: int | None = None,
    timeout: float | None = None,
    trace_dir: str | None = None,
    spec_sources: list[str] | None = None,
    rules_file: str | None = None,
    scoped_rules: list[str] | None = None,
    context_file: str | None = None,
    prompts_dir: str | None = None,
    review_depth: str | None = None,
    base_sha: str | None = None,
    head_sha: str | None = None,
    no_threads: bool = False,
    diff_file: str | None = None,
    as_of: str | None = None,
    description_file: str | None = None,
    no_description: bool = False,
    repo_dir: str | None = None,
    full_review: bool = False,
    config_file: Path | None = None,
    ci_wiring: str | None = None,
    ci_wiring_globs: list[str] | None = None,
    evidence_files: list[str] | None = None,
    context_standards_globs: list[str] | None = None,
    routing_probe: str | None = None,
    ticket_ids_from_title: str | None = None,
    vuln_scan: str | None = None,
    metadata_rules: str | None = None,
    forge: Any = None,
    eval_pins: str | None = None,
    history: bool = False,
) -> Any:
    replay = _resolve_replay(
        url, base_sha=base_sha, head_sha=head_sha, no_threads=no_threads,
        diff_file=diff_file, as_of=as_of, description_file=description_file,
        no_description=no_description,
    )
    # The diff file is read with the flags, before the URL is parsed, so an
    # unreadable one exits 2 whatever the URL. Without --pr-url it is the
    # whole input: a synthetic "local" ref, and no forge is ever built.
    if replay is not None and replay.diff_file is not None:
        replay = replace(replay, diff_text=_read_diff_file(replay.diff_file))
    if replay is not None and replay.description_file is not None:
        replay = replace(
            replay, description_text=_read_description_file(replay.description_file),
        )
    if url is None:
        ref = LocalDiffForge.ref_for(replay.diff_file)
    else:
        ref = detect_forge(url)
        if ref is None:
            return None
    # --max-chunks, --timeout, --spec, --rules-file, --scoped-rules,
    # --context-file, --prompts-dir and --evidence-file arrive as
    # load_config overrides (None is
    # ignored, "" is not), so each flag rides exactly the path its environment
    # variable does: --max-chunks and --timeout are range-checked on the same
    # pass as PRXREF_MAX_CHUNKS and PRXREF_LLM_TIMEOUT, --spec and
    # --scoped-rules replace PRXREF_SPEC_SOURCES / PRXREF_SCOPED_RULES
    # wholesale rather than merging with them, and --rules-file "" /
    # --scoped-rules "" / --context-file "" / --prompts-dir "" blank their
    # variable for one run. Precedence is derived once, here. There is
    # deliberately no way to inject a pre-built config dict: that would bypass
    # _check_ranges and make every range guarantee conditional on nobody using
    # the bypass. --timeout only ever feeds llm_timeout, for the LLM client:
    # orchestrate_review has no timeout parameter.
    pins = _resolve_eval_pins(eval_pins)
    pinned = _apply_eval_pins(
        pins,
        ci_wiring=ci_wiring,
        context_standards_globs=context_standards_globs,
        routing_probe=routing_probe,
        ticket_ids_from_title=ticket_ids_from_title,
        vuln_scan=vuln_scan,
    )
    cfg, layers = load_config_with_sources(
        config_file=config_file,
        max_chunks=max_chunks,
        llm_timeout=timeout,
        trace_dir=trace_dir,
        spec_sources=spec_sources,
        review_rules=rules_file,
        scoped_rules=scoped_rules,
        ticket_context_file=context_file,
        prompts_dir=prompts_dir,
        review_depth=review_depth,
        ci_wiring_globs=ci_wiring_globs,
        evidence_files=evidence_files,
        metadata_rules=metadata_rules,
        eval_pins=eval_pins,
        **pinned,
        # The operator typed a flag, so a rejection has to name the flag. Only
        # the CLI knows that spelling; config takes the label and reports it.
        source_labels={
            "max_chunks": "--max-chunks",
            "llm_timeout": "--timeout",
            "spec_sources": "--spec",
            "review_rules": "--rules-file",
            "scoped_rules": "--scoped-rules",
            "ticket_context_file": "--context-file",
            "prompts_dir": "--prompts-dir",
            "review_depth": "--review-depth",
            "ci_wiring": "--ci-wiring",
            "ci_wiring_globs": "--ci-wiring-globs",
            "evidence_files": "--evidence-file",
            "context_standards_globs": "--context-standards-globs",
            "metadata_rules": "--metadata-rules",
            "eval_pins": "--eval-pins",
            **dict.fromkeys(pins or (), "--eval-pins"),
        },
    )
    # One glyph table per process: review, the webhook daemon (every webhook
    # review loads the same environment and file) and eval run all pass here.
    markers.configure(cfg["severity_markers"])
    config_stamp = _config_file_stamp(config_file)
    # The rules files, the ticket file, the prompts directory and --repo-dir
    # are read here, after config and before make_forge and the LLM client, so
    # an unusable one exits 2 before any network I/O. load_config stays I/O-free.
    # Each is reported under the input that supplied its path: the flag
    # whenever it was given, the config file when it set the path, else the
    # variable. `config check` opens them through the same helper, so it
    # fails exactly where this would.
    inputs = load_path_inputs(cfg, layers, config_file=config_file, loaders=_path_loaders())
    rules, scoped, ticket, prompts = inputs.rules, inputs.scoped, inputs.ticket, inputs.prompts
    evidence = inputs.evidence
    repo = _open_repo_dir(repo_dir)
    # PRXREF_DRY_RUN is the standing "never write to the forge" switch and
    # --no-post is the per-invocation one; either alone suppresses posting, so
    # the flag still wins when the environment says nothing. This sits inside
    # _run_review rather than in _cmd_review because the webhook daemon calls
    # _run_review directly with post=True, and the daemon is precisely the
    # thing an operator wants to watch before pointing it at a busy repo.
    if post and cfg["dry_run"]:
        logger.info("PRXREF_DRY_RUN=1: reviewing %s without posting to the forge", ref.url)
        post = False
    # A replay reviews a pinned input for evaluation, never the live PR as it
    # stands, so it must never write: any replay flag turns posting off, with
    # or without --no-post. The replay forges also refuse every write.
    if replay is not None and post:
        logger.info("replay run: posting to the forge is disabled")
        post = False
    if url is None:
        forge = LocalDiffForge(
            replay.diff_text, path=replay.diff_file,
            description=(
                replay.description_text if replay.description_file is not None
                else "" if replay.no_description else None
            ),
        )
    else:
        forge = forge if forge is not None else make_forge(ref)
        if replay is not None:
            forge = _replay_forge(forge, ref, replay)
    if not cfg["stable_ids"]:
        logger.warning(
            "PRXREF_STABLE_IDS (stable_ids) is deprecated and ignored: "
            "stable finding ids are always on"
        )
    incremental = cfg["incremental"]
    full_review_reason: str | None = None
    if incremental == "on" and full_review:
        logger.info("--full-review: reviewing every file although PRXREF_INCREMENTAL=on")
        full_review_reason = "--full-review"
    elif incremental == "on" and cfg["fail_on"] != "never":
        logger.info(
            "PRXREF_FAIL_ON=%s: reviewing every file although PRXREF_INCREMENTAL=on, "
            "because a gate's verdict must see the whole PR", cfg["fail_on"],
        )
        full_review_reason = f"PRXREF_FAIL_ON={cfg['fail_on']}"
    elif incremental == "on" and history and cfg["fail_on_regression"] == "on":
        logger.info(
            "PRXREF_FAIL_ON_REGRESSION=on: reviewing every file although "
            "PRXREF_INCREMENTAL=on, because the gate compares whole PRs",
        )
        full_review_reason = "PRXREF_FAIL_ON_REGRESSION=on"
    # Issue #46: only `prxref review` passes history=True. The webhook daemon
    # and the gate review many repositories from one working directory, so a
    # single relative history file there would mix them.
    history_path = str(cfg["history_file"] or "").strip() if history else ""
    baseline = (
        review_history.baseline(review_history.read(history_path)) if history_path else None
    )
    # Not a config key: a hint this caller adds for the LLM factory, which
    # the layers know here and the resolved cfg cannot express on its own
    # (it always carries an llm_timeout value, so default and explicit are
    # indistinguishable inside the factory). Only a default timeout keeps
    # the prompt-scaled deadline (issue #72).
    cfg["LLM_TIMEOUT_IS_DEFAULT"] = layers.get("llm_timeout") == "default"
    llm = importlib.import_module("prxref.llm_backends").create_llm_client(cfg)
    orchestrate = importlib.import_module("prxref.orchestrator").orchestrate_review
    result = orchestrate(
        forge=forge,
        ref=ref,
        llm=llm,
        post=post,
        # Lowercase, and indexed rather than .get(): load_config returns
        # lowercase, unprefixed keys and always returns every one of them. The
        # uppercase spelling that used to be here silently pinned every run to
        # the literal default, so PRXREF_MAX_CHUNKS never reached the pipeline.
        max_chunks=cfg["max_chunks"],
        max_tokens=cfg["llm_max_tokens"],
        token_budget=cfg["chunk_token_budget"],
        max_files_per_chunk=cfg["chunk_max_files"],
        context_lines=cfg["chunk_context_lines"],
        max_workers=cfg["max_workers"],
        max_inline_comments=cfg["max_inline_comments"],
        # Passed explicitly so the resolved config wins: apply_quality_gate
        # otherwise falls back to re-reading the environment itself, which
        # discards any value an override or a .env-driven load resolved.
        confidence_floor=cfg["confidence_floor"],
        max_errors=cfg["max_error_findings"],
        max_warning_findings=cfg["max_warning_findings"],
        max_outofscope_findings=cfg["max_outofscope_findings"],
        max_findings_per_rule=cfg["max_findings_per_rule"],
        group_findings=cfg["group_findings"],
        dedup_similarity=cfg["dedup_similarity"],
        dedup_code_overlap=cfg["dedup_code_overlap"],
        post_mode=cfg["post_mode"],
        post_verdict=cfg["post_verdict"],
        summary_bullet_separator=cfg["summary_bullet_separator"],
        trace_file=cfg["trace_file"],
        trace_dir=cfg["trace_dir"],
        spec_sources=cfg["spec_sources"],
        spec_max_chars=cfg["spec_max_chars"],
        spec_digest_tokens=cfg["spec_digest_tokens"],
        jira_base_url=cfg["jira_base_url"],
        jira_email=cfg["jira_email"],
        jira_api_token=cfg["jira_api_token"],
        rules=rules,
        ticket=ticket,
        ticket_ids_from_title=cfg["ticket_ids_from_title"],
        ticket_context_max_chars=cfg["ticket_context_max_chars"],
        # Already parsed by load_config into {model: costs.ModelPrice}.
        price_table=cfg["price_table"],
        post_cost=cfg["post_cost"],
        size_warn_lines=cfg["size_warn_lines"],
        size_warn_files=cfg["size_warn_files"],
        size_ignore_globs=cfg["size_ignore_globs"],
        review_skip_globs=cfg["review_skip_globs"],
        **_metadata_rule_kwargs(cfg, inputs.metadata),
        replay=(
            replay.stamp(has_forge=url is not None, pin=getattr(forge, "description_pin", None))
            if replay is not None else None
        ),
        prompts=prompts,
        scoped_rules=scoped,
        scoped_rules_max_chars=cfg["scoped_rules_max_chars"],
        repo_context=cfg["repo_context"],
        repo_context_max_chars=cfg["repo_context_max_chars"],
        repo_context_max_reads=cfg["repo_context_max_reads"],
        repo_context_max_chunk_reads=cfg["repo_context_max_chunk_reads"],
        context_contract_globs=cfg["context_contract_globs"],
        context_exclude_globs=cfg["context_exclude_globs"],
        context_standards_globs=cfg["context_standards_globs"],
        context_standards_max_chars=cfg["context_standards_max_chars"],
        repo_dir=repo,
        llm_parse_retries=cfg["llm_parse_retries"],
        context_followup=cfg["context_followup"],
        default_branch_check=cfg["default_branch_check"],
        verify_errors=cfg["verify_errors"],
        verify_errors_max=cfg["verify_errors_max"],
        rule_scoping=cfg["rule_scoping"],
        review_depth=cfg["review_depth"],
        suggestions=cfg["suggestions"],
        routing_probe=cfg["routing_probe"],
        incremental=incremental,
        full_review=full_review_reason is not None,
        full_review_reason=full_review_reason,
        ci_wiring=None if layers.get("ci_wiring") == "default" else cfg["ci_wiring"],
        ci_wiring_globs=cfg["ci_wiring_globs"],
        vuln_scan=cfg["vuln_scan"],
        osv_url=cfg["osv_url"],
        vuln_max=cfg["vuln_max"],
        evidence=evidence,
        evidence_max_chars=cfg["evidence_max_chars"],
        verdict_store=cfg["verdict_store"],
        learnings=inputs.learnings,
        rules_source=cfg["rules_source"],
        describe_mode=cfg["describe"],
        labels_mode=cfg["labels"],
        llm_require_models=cfg["llm_require_models"],
        stability_passes=cfg["stability_passes"],
        stability_min_agree=cfg["stability_min_agree"],
        history_baseline=baseline,
    )
    if isinstance(result, dict):
        result["config_file"] = config_stamp
        result["eval_pins"] = pins
        result["history"] = (
            _history_record(
                result, path=history_path, baseline=baseline, pr=ref.number,
                gate=cfg["fail_on_regression"] == "on",
                tolerance=float(cfg["regression_tolerance"]),
            )
            if baseline is not None else None
        )
        _metrics_observe(result)
        _dashboard_observe(result, pr_url=None if url is None else ref.url)
    _notify(result, cfg, ref=ref, post=post)
    return result


_PIN_FLAGS = {
    "ci_wiring": "--ci-wiring",
    "context_standards_globs": "--context-standards-globs",
}


def _resolve_eval_pins(eval_pins: str | None) -> dict[str, Any] | None:
    """The eval pins a review applies (#137): ``None`` unless they are on.

    ``eval_pins`` is ``--eval-pins`` (``"on"``) or ``None``, which leaves
    ``PRXREF_EVAL_PINS`` to decide. The value is resolved before the main
    config load because it decides that load's overrides. When on, the
    mapping is a fresh copy of :data:`prxref.evals.EVAL_PINS` from the same
    helper ``eval run`` uses, so the two can never apply different pins.
    This load only reads ``eval_pins``, so it holds ``ticket_ids_from_title``
    off: a Jira setup the pins are about to switch off must not exit 2 here.
    """
    resolved = load_config(
        eval_pins=eval_pins, ticket_ids_from_title="off",
        source_labels={"eval_pins": "--eval-pins"},
    )
    if resolved["eval_pins"] != "on":
        return None
    return importlib.import_module("prxref.evals")._pins()


def _apply_eval_pins(pins: dict[str, Any] | None, **given: Any) -> dict[str, Any]:
    """The pinnable overrides of one review, with ``pins`` laid over them.

    ``eval run`` passes the pins as the top keyword layer, above the
    environment and the config file, and so does this: a pin also wins over
    a flag that sets the same key, as nothing in an eval run can override
    one. A flag the pins override is logged at WARNING, naming it.
    """
    overrides = dict(given)
    for key, value in (pins or {}).items():
        explicit = overrides.get(key)
        if explicit is not None and explicit != value:
            logger.warning(
                "--eval-pins: %s %r is overridden by the eval pin %r",
                _PIN_FLAGS.get(key, key), explicit, value,
            )
        overrides[key] = value
    return overrides


def _config_file_stamp(path: Path | None) -> dict[str, Any] | None:
    """The run record's ``config_file`` (#38): ``None`` without a file.

    Otherwise ``{"path", "sha256", "keys"}``: the file as errors name it
    (relative to the working directory when inside it), the sha256 of its
    bytes, and the sorted keys it sets, including any a later layer
    overrode. A file that cannot be read is a ``ConfigError`` naming it.
    """
    if path is None:
        return None
    display = _display_path(path)
    keys = sorted(read_config_file(path, display=display))
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise ConfigError(f"{display}: cannot read config file: {exc.strerror}") from exc
    return {"path": display, "sha256": digest, "keys": keys}


def _resolve_config_file(args: argparse.Namespace) -> Path | None:
    """The config file ``review``, ``eval run`` and ``config check`` read (#38).

    ``--no-config`` is an explicit ``off``; otherwise ``--config``, then
    ``PRXREF_CONFIG_FILE``, then ``.prxref.toml`` in the working directory,
    as :func:`prxref.config.find_config_file` resolves them.
    """
    explicit = "off" if getattr(args, "no_config", False) else getattr(args, "config", None)
    return find_config_file(explicit=explicit)


def _serve_config_file(explicit: str | None) -> Path | None:
    """The config file the webhook daemon reads: named, never discovered (#38).

    Only ``--config`` or ``PRXREF_CONFIG_FILE`` can name one, and ``off``
    in either reads none. The daemon's working directory is not the
    repository it reviews, so ``.prxref.toml`` there is never read.
    """
    if (explicit is None or not explicit.strip()) and not os.environ.get(CONFIG_FILE_ENV, "").strip():
        return None
    return find_config_file(explicit=explicit)


def _webhook_handler(url: str, *, config_file: Path | None = None) -> None:
    """Review one webhook-delivered PR, posting unless PRXREF_DRY_RUN is set.

    ``post=True`` is the daemon's intent, not its last word: ``_run_review``
    downgrades it when the configured dry run says so, which is the only way to
    observe the daemon against a real repo without writing to it.

    ``context_file=""`` blanks ``PRXREF_TICKET_CONTEXT_FILE`` for every
    webhook, and ``evidence_files=[""]`` blanks
    ``PRXREF_EVIDENCE_FILES`` the same way: one static ticket or evidence
    file cannot describe every PR the daemon sees, so its findings always
    carry scope ``unknown`` and no unit's prompt carries evidence. The
    team rules file, the ``PRXREF_SCOPED_RULES`` files and the
    ``PRXREF_PROMPTS_DIR`` templates still come from the daemon's
    environment, re-read on every webhook. The
    daemon passes no replay flag, so it never replays. ``config_file`` is
    the file ``serve --config`` or ``PRXREF_CONFIG_FILE`` named, re-read on
    every webhook, or ``None`` for none.
    """
    try:
        _run_review(
            url, post=True, context_file="", evidence_files=[""],
            config_file=config_file,
        )
    except Exception:
        logger.exception("webhook review failed for %s", url)


def _run_reply_sweep(
    url: str, *, config_file: Path | None = None, post: bool = True,
) -> tuple[str, list[dict[str, Any]] | None]:
    """One thread-reply sweep (#32) over ``url``: ``(mode, records)``.

    Loads the configuration (``config_file`` between the defaults and the
    environment) and returns ``(mode, [])`` without building a forge or a
    client when ``thread_replies`` is ``off``, and ``(mode, None)`` for a
    URL no forge recognises. Otherwise it builds the forge and the LLM
    client and runs :func:`prxref.replies.answer_replies`; ``post=False``
    or ``PRXREF_DRY_RUN`` posts nothing. A configuration error raises
    ``ConfigError``; a failure inside the sweep is a ``failed`` record.
    """
    cfg, layers = load_config_with_sources(config_file=config_file)
    mode = cfg["thread_replies"]
    if mode == "off":
        return mode, []
    templates = importlib.import_module("prxref.prompt_templates")
    template = templates.load_reply_template(
        cfg["prompts_dir"],
        source=path_input_source("prompts_dir", layers, config_file=config_file),
    )
    ref = detect_forge(url)
    if ref is None:
        return mode, None
    forge = make_forge(ref)
    cfg["LLM_TIMEOUT_IS_DEFAULT"] = layers.get("llm_timeout") == "default"
    llm = importlib.import_module("prxref.llm_backends").create_llm_client(cfg)
    records = importlib.import_module("prxref.replies").answer_replies(
        forge, ref,
        mode=mode,
        mention=cfg["reply_mention"],
        max_replies=cfg["reply_max"],
        llm=llm,
        context_chars=cfg["reply_context_chars"],
        post=post and not cfg["dry_run"],
        template=template,
    )
    return mode, records


def _reply_line(record: dict[str, Any]) -> str:
    where = (
        f"{record.get('path')}:{record.get('line')}" if record.get("kind") == "inline"
        else "pr comments" if record.get("kind") == "pr" else "-"
    )
    target = record.get("reply_to") or "-"
    reason = f" ({record['reason']})" if record.get("reason") else ""
    model = f" model={record['model']}" if record.get("model") else ""
    return f"{record.get('outcome')}{reason}: {record.get('kind') or '-'} {where} reply_to={target}{model}"


def _webhook_reply_handler(url: str, *, config_file: Path | None = None) -> None:
    """Answer one comment webhook (#32): a reply sweep over ``url``, posting unless PRXREF_DRY_RUN.

    Re-reads the configuration (and ``config_file``) on every webhook, so
    ``thread_replies=off``, the default, logs one line and reads nothing.
    Never raises: a failure is logged.
    """
    try:
        mode, records = _run_reply_sweep(url, config_file=config_file, post=True)
    except Exception:
        logger.exception("webhook thread reply failed for %s", url)
        return
    if mode == "off":
        logger.info("thread replies are off (PRXREF_THREAD_REPLIES); comment webhook for %s ignored", url)
        return
    if records is None:
        logger.warning("thread replies: unrecognized PR URL %r", url)
        return
    for record in records:
        logger.info("thread reply %s: %s", url, _reply_line(record))


def _cmd_reply(args: argparse.Namespace) -> int:
    """``prxref reply --pr-url URL``: one reply sweep, one printed line per conversation (#32).

    Exits 2 on a configuration error and 0 otherwise, a failed sweep
    included (advisor, not gate). ``--dry-run`` prints each answer under its
    line instead of posting it.
    """
    try:
        config_file = _resolve_config_file(args)
        mode, records = _run_reply_sweep(args.pr_url, config_file=config_file, post=not args.dry_run)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"reply failed: {exc}", file=sys.stderr)
        logger.debug("reply failed with traceback", exc_info=True)
        return 0
    if mode == "off":
        print("thread replies are off (PRXREF_THREAD_REPLIES=off); nothing read or answered")
        return 0
    if records is None:
        print(f"unrecognized PR URL {args.pr_url!r}; nothing answered", file=sys.stderr)
        return 0
    if not records:
        print("no conversations to answer")
    for record in records:
        print(_reply_line(record))
        if record.get("outcome") == "dry-run" and record.get("body"):
            print(_fmt_indented_body(record["body"]))
    return 0


def _history_skip_reason(result: dict[str, Any]) -> str | None:
    """Why a finished run is left out of the history (#46), ``None`` to record it.

    A run that did not complete (verdict ``Error`` or ``Incomplete``, or any
    failed review unit, whatever the verdict) and an incremental run scoped
    to part of the PR both count fewer findings than the PR has.
    """
    verdict = result.get("verdict")
    if verdict in ("Error", "Incomplete"):
        return f"verdict {verdict}"
    failed = result.get("chunks_failed")
    if isinstance(failed, int) and failed > 0:
        return "partial review"
    incremental = result.get("incremental")
    if isinstance(incremental, dict) and incremental.get("mode") not in (None, "full"):
        return "incremental review of part of the PR"
    return None


def _history_record(
    result: dict[str, Any], *, path: str, baseline: review_history.Baseline,
    pr: object, gate: bool, tolerance: float,
) -> dict[str, Any]:
    """Append this run to the history file and return the run's ``history`` record (#46).

    Keys, in order: ``file`` (as configured), ``written``, ``reason`` (why
    nothing was appended, else ``None``), ``error`` (the append failure, else
    ``None``), ``read_error``, ``skipped_lines`` (corrupt lines skipped on
    read), ``prior_runs`` and ``mean`` (the baseline the trend and the gate
    used, read before the review), ``window``, ``trend`` (the line the
    summary carries, ``None`` without one) and ``regression``
    (:func:`prxref.history.regression`). A failure is logged and recorded
    here; it never changes the verdict or the exit code.
    """
    seen = result.get("history") if isinstance(result.get("history"), dict) else {}
    reason = _history_skip_reason(result)
    error: str | None = None
    if reason is None:
        entry = review_history.make_line(
            result, pr=pr, head_sha=str(seen.get("head_sha") or ""), version=prxref.__version__,
        )
        error = review_history.append(path, entry)
    total = len(result.get("findings_active") or [])
    if reason is None:
        regression = review_history.regression(baseline, total, enabled=gate, tolerance=tolerance)
    else:
        regression = {
            "enabled": gate, "fired": False, "threshold": None,
            "reason": f"skipped: {reason}" if gate else "off",
        }
    mean = baseline.mean
    return {
        "file": path,
        "written": reason is None and error is None,
        "reason": reason,
        "error": error,
        "read_error": baseline.error,
        "skipped_lines": baseline.skipped,
        "prior_runs": baseline.prior_runs,
        "mean": None if mean is None else round(mean, 4),
        "window": baseline.window,
        "trend": (seen.get("trend") or None) if reason is None else None,
        "regression": regression,
    }


def _regression_exit(result: Any) -> tuple[int, str | None]:
    """The exit code ``PRXREF_FAIL_ON_REGRESSION`` adds (#46): 1 only on a measured regression.

    Read from the run's ``history.regression`` record, so the gate and the
    record can never disagree. Anything else, the gate off included, is 0.
    """
    hist = result.get("history") if isinstance(result, dict) else None
    gate = hist.get("regression") if isinstance(hist, dict) else None
    if not isinstance(gate, dict) or not gate.get("fired"):
        return 0, None
    total = len(result.get("findings_active") or [])
    return 1, (
        f"PRXREF_FAIL_ON_REGRESSION=on: {total} active finding{'s' if total != 1 else ''} "
        f"is above {gate.get('threshold'):g}, the mean of {hist.get('mean'):g} per PR over "
        f"the last {hist.get('prior_runs')} runs plus the tolerance; exiting 1"
    )


def _fail_on_exit(result: Any, fail_on: str) -> tuple[int, str | None]:
    """The exit code a returned review result earns under the ``fail_on`` policy.

    ``never`` is always 0. Under ``error`` and ``any``, a result with verdict
    ``Error`` or ``Incomplete`` exits 1 whatever its findings: the
    orchestrator returns ``Error`` instead of raising when the forge could
    not be read, the diff could not be parsed or chunked, or every chunk
    review failed, and ``Incomplete`` when some did (issue #72) — both are
    reviews that did not complete, the same outcome as the crash
    ``_cmd_review`` gates, and one a gating lane must not read as green.

    Otherwise severity is compared exactly as the verdict is built in the
    orchestrator (``Request-Changes`` iff an active finding has severity
    ``error``, or ``thread_dedup.open_errors`` counts an error still open in
    an existing thread, issue #117), so the gate and the posted verdict can
    never disagree about what counts. A result without parseable findings is tolerated the way
    ``_fmt_counts`` tolerates one: nothing countable means nothing to gate on.

    Returns the exit code and, when the gate fires, the stderr line that says
    why — silence would read as a crash rather than a decision.
    """
    if fail_on == "never":
        return 0, None
    if isinstance(result, dict) and result.get("verdict") in ("Error", "Incomplete"):
        return 1, (
            f"PRXREF_FAIL_ON={fail_on}: review did not complete "
            f"(verdict {result.get('verdict')}); exiting 1"
        )
    findings = result.get("findings_active") if isinstance(result, dict) else None
    if not isinstance(findings, list):
        return 0, None
    if fail_on == "error":
        hits = [f for f in findings if getattr(f, "severity", None) == "error"]
    else:
        hits = findings
    thread_dedup = result.get("thread_dedup")
    open_errors = thread_dedup.get("open_errors", 0) if isinstance(thread_dedup, dict) else 0
    if not isinstance(open_errors, int):
        open_errors = 0
    if not hits and not open_errors:
        return 0, None
    if not hits:
        plural = "" if open_errors == 1 else "s"
        return 1, (
            f"PRXREF_FAIL_ON={fail_on}: {open_errors} error finding{plural} "
            f"still open in existing threads; exiting 1"
        )
    plural = "" if len(hits) == 1 else "s"
    return 1, (
        f"PRXREF_FAIL_ON={fail_on}: review found {len(hits)} "
        f"active finding{plural}; exiting 1"
    )


def _emit_fallback(
    result: Any, *, json_format: bool, environ: Any = None,
) -> None:
    """Emit a degraded review through the CI it runs under (issue #48).

    Does nothing unless ``result["degraded"]`` is a dict, i.e. a post
    failed or a review unit did (#72: the partial-review banner rides the
    same summary key). The CI is :func:`prxref.ci_fallback.detect_ci` of
    ``environ``
    (``os.environ`` by default), and only the active findings are emitted:

    - GitHub Actions: the annotation lines on stdout (``github-annotations``,
      text format only), and the summary markdown appended to the file named
      by ``GITHUB_STEP_SUMMARY`` when that is set (``github-step-summary``);
    - Azure Pipelines: the ``##vso`` logging commands on stdout
      (``azure-logging``, text format only);
    - GitLab CI: :data:`prxref.ci_fallback.GITLAB_REPORT_FILE` written in the
      working directory, replacing any existing file (``gitlab-codequality``);
    - Bitbucket Pipelines and no CI: the summary markdown logged at WARNING
      (``log``).

    Under ``--format json`` the stdout lines are skipped so stdout stays one
    JSON document, and are left out of ``fallback``. Every CI then logs one
    WARNING line naming the cause. ``degraded["fallback"]`` lists what was
    emitted and ``degraded["annotations"]`` counts the stdout lines or report
    entries. Never raises: a failed write is logged at WARNING and left out
    of ``fallback``, and any other failure is logged and stops the emission.
    """
    try:
        _emit_fallback_unguarded(result, json_format=json_format, environ=environ)
    except Exception as e:  # noqa: BLE001
        logger.warning("could not emit the review through the CI fallback: %s", e)


def _emit_fallback_unguarded(result: Any, *, json_format: bool, environ: Any) -> None:
    degraded = result.get("degraded") if isinstance(result, dict) else None
    if not isinstance(degraded, dict):
        return
    env = os.environ if environ is None else environ
    ci = ci_fallback.detect_ci(env)
    findings = [
        f for f in result.get("findings_active") or []
        if getattr(f, "drop_reason", None) is None
    ]
    markdown = ci_fallback.step_summary_markdown(
        str(result.get(ci_fallback.DEGRADED_SUMMARY_KEY) or ""),
    )
    emitted: list[str] = []
    degraded["fallback"] = emitted
    degraded["annotations"] = 0
    if ci == ci_fallback.CI_GITHUB:
        if not json_format:
            lines = ci_fallback.github_annotations(findings)
            _print_lines(lines)
            emitted.append("github-annotations")
            degraded["annotations"] += len(lines)
        summary_path = env.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            try:
                with open(summary_path, "a", encoding="utf-8") as fh:
                    fh.write(markdown)
                emitted.append("github-step-summary")
            except OSError as e:
                logger.warning("could not append the review to GITHUB_STEP_SUMMARY: %s", e)
    elif ci == ci_fallback.CI_AZURE:
        if not json_format:
            lines = ci_fallback.azure_log_issues(findings)
            _print_lines(lines)
            emitted.append("azure-logging")
            degraded["annotations"] += len(lines)
    elif ci == ci_fallback.CI_GITLAB:
        entries = ci_fallback.gitlab_codequality(findings)
        try:
            Path(ci_fallback.GITLAB_REPORT_FILE).write_text(
                json.dumps(entries, indent=2) + "\n", encoding="utf-8",
            )
            emitted.append("gitlab-codequality")
            degraded["annotations"] += len(entries)
        except OSError as e:
            logger.warning("could not write %s: %s", ci_fallback.GITLAB_REPORT_FILE, e)
    else:
        logger.warning("%s", markdown.rstrip("\n"))
        emitted.append("log")
    logger.warning(
        "prxref could not post (%s); the review is in this log", degraded.get("cause"),
    )


def _print_lines(lines: list[str]) -> None:
    for line in lines:
        print(line)
    sys.stdout.flush()


def _cmd_review(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    # The policy is resolved before the run, not taken from _run_review's
    # config: a review that fails to complete is precisely the outcome the
    # knob must gate, so the value has to be known before orchestration can
    # fail. The title ticket key is held off here: this read needs only
    # fail_on and fallback, and _run_review validates the key after any eval
    # pin has switched it off. load_config is a pure read of the same environment, and
    # _run_review loads it again with the flag overrides — within one process
    # the two cannot disagree. fail_on and fallback can only be set in the
    # environment, so the policy never needs the repository config file.
    try:
        config_file = _resolve_config_file(args)
        policy = load_config(ticket_ids_from_title="off")
        fail_on = policy["fail_on"]
        fallback = policy["fallback"]
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    try:
        result = _run_review(
            args.pr_url,
            post=not args.no_post,
            max_chunks=args.max_chunks,
            timeout=args.timeout,
            trace_dir=args.trace_dir,
            spec_sources=args.spec,
            rules_file=args.rules_file,
            scoped_rules=args.scoped_rules,
            context_file=args.context_file,
            prompts_dir=args.prompts_dir,
            review_depth=args.review_depth,
            base_sha=args.base_sha,
            head_sha=args.head_sha,
            no_threads=args.no_threads,
            diff_file=args.diff_file,
            as_of=args.as_of,
            description_file=args.description_file,
            no_description=args.no_description,
            repo_dir=args.repo_dir,
            full_review=args.full_review,
            config_file=config_file,
            ci_wiring=args.ci_wiring,
            ci_wiring_globs=(
                [g.strip() for g in args.ci_wiring_globs.split(",") if g.strip()] or None
                if args.ci_wiring_globs is not None else None
            ),
            evidence_files=args.evidence_file,
            context_standards_globs=_standards_globs_arg(args.context_standards_globs),
            metadata_rules=args.metadata_rules,
            eval_pins="on" if args.eval_pins else None,
            history=True,
        )
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"review failed: {exc}", file=sys.stderr)
        logger.debug("review failed with traceback", exc_info=True)
        if fail_on != "never":
            print(
                f"PRXREF_FAIL_ON={fail_on}: review failed before completing; "
                "exiting 1",
                file=sys.stderr,
            )
            return 1
        return 0

    if result is None:
        print(
            f"unrecognized PR URL {args.pr_url!r} — expected a Bitbucket "
            "pull-requests, GitHub pull, or GitLab merge_requests link "
            "(bitbucket.org, github.com, gitlab.com, or a self-hosted "
            "Bitbucket Data Center, GitHub Enterprise Server, or GitLab "
            "host), a Gitea or Forgejo pulls link (any host, Codeberg "
            "included), or an Azure DevOps pullrequest link (dev.azure.com, "
            "*.visualstudio.com, or an Azure DevOps Server host); the URL "
            "must keep the forge's own path shape.",
            file=sys.stderr,
        )
        return 0

    elapsed = time.perf_counter() - t0
    if fallback == "auto":
        _emit_fallback(result, json_format=args.format == "json")
    if args.format == "json":
        print(json.dumps(_build_json_result(result)))
    else:
        stamp = result.get("config_file") if isinstance(result, dict) else None
        if args.verbose and isinstance(stamp, dict):
            logger.info("config: %s (%d keys)", stamp["path"], len(stamp["keys"]))
        _print_summary(result, elapsed, verbose=args.verbose)
        if args.no_post or args.verbose:
            _print_findings(result)
    code, note = _fail_on_exit(result, fail_on)
    if note:
        print(note, file=sys.stderr)
    regression_code, regression_note = _regression_exit(result)
    if regression_note:
        print(regression_note, file=sys.stderr)
    return max(code, regression_code)


def _cmd_serve(args: argparse.Namespace) -> int:
    """Run the webhook daemon; a config file ``--config`` or ``PRXREF_CONFIG_FILE`` names is checked first.

    A missing or invalid named file exits 2 before the daemon listens. With
    no file named, the handler is :func:`_webhook_handler` itself.
    """
    try:
        config_file = _serve_config_file(getattr(args, "config", None))
        if config_file is not None:
            read_config_file(config_file, display=_display_path(config_file))
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    # Said once at startup rather than per webhook: _webhook_handler blanks
    # the variable on every review, and an operator who set it should learn
    # that before the first PR arrives, not infer it from unscoped findings.
    if os.environ.get("PRXREF_TICKET_CONTEXT_FILE", "").strip():
        logger.warning(
            "PRXREF_TICKET_CONTEXT_FILE is ignored by prxref serve: one file "
            "cannot describe every PR"
        )
    handler = (
        _webhook_handler if config_file is None
        else functools.partial(_webhook_handler, config_file=config_file)
    )
    reply_handler = (
        _webhook_reply_handler if config_file is None
        else functools.partial(_webhook_reply_handler, config_file=config_file)
    )
    serve_fn = importlib.import_module("prxref.webhooks").serve
    metrics_server = None
    extra: dict[str, Any] = {}
    if os.environ.get("PRXREF_RELEASE_NOTES_FILE", "").strip():
        extra["release_note_handler"] = _webhook_release_note_handler
    try:
        metrics_server =importlib.import_module("prxref.metrics").start_from_env()
        dashboard_server = importlib.import_module("prxref.dashboard").start_from_env()
    except ConfigError as exc:
        if metrics_server is not None:
            metrics_server.shutdown()
            metrics_server.server_close()
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    try:
        serve_fn(
            port=args.port, host=args.host, handler=handler, reply_handler=reply_handler, **extra,
        )
    finally:
        for server in (metrics_server, dashboard_server):
            if server is not None:
                server.shutdown()
                server.server_close()
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    """Route ``eval run|score|compare|verdict|campaign|dashboard|mine`` to ``prxref.evals`` and return its exit code.

    ``prxref.evals`` is imported here rather than at module top, because the
    eval modules must never import the CLI back. For the same reason ``run``
    is handed :func:`_run_review` and :func:`_build_json_result` as keyword
    arguments. A ``ConfigError`` from any action exits 2, printed exactly as
    ``review`` prints one.
    """
    evals = importlib.import_module("prxref.evals")
    action = {
        "run": lambda parsed: evals.eval_run(
            parsed, run_review=_run_review, build_record=_build_json_result,
        ),
        "score": evals.eval_score,
        "compare": evals.eval_compare,
        "verdict": evals.eval_verdict,
        "campaign": evals.eval_campaign,
        "dashboard": evals.eval_dashboard,
        "mine": evals.eval_mine,
    }[args.eval_command]
    try:
        return action(args)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2


def _cmd_trace_render(args: argparse.Namespace) -> int:
    """Render a JSONL trace to a self-contained HTML pipeline view.

    Exit 2 on a missing or unreadable trace, matching the configuration-error
    contract: the operator named a path that is not there, which is the same
    class of mistake as a malformed env var, not a review failure.
    """
    src = Path(args.trace_file)
    if not src.is_file():
        logger.error("trace render: no such trace file: %s", src)
        return 2
    out = Path(args.out) if args.out else src.with_suffix(".html")
    try:
        written = render_file(src, out)
    except OSError as e:
        logger.error("trace render: could not write %s: %s", out, e)
        return 2
    print(written)
    return 0


def _cmd_prompts_export(args: argparse.Namespace) -> int:
    """Write the packaged prompt templates to ``DIR``, printing one written path per line.

    Exit 2 when an existing template would be overwritten without
    ``--force``, or when ``DIR`` cannot be created or written: both are
    ``ConfigError``, reported as ``review`` reports one, and the refusal
    writes nothing.
    """
    try:
        written = export_prompt_templates(args.prompts_export_dir, force=args.force)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    for path in written:
        print(path)
    return 0


def _cmd_learnings_harvest(args: argparse.Namespace) -> int:
    """Print candidate learnings for the won't-fix prxref threads of ``--pr-url`` (#33).

    Reads the PR's existing threads through the forge's ``list_threads``
    and keeps each one :func:`prxref.learnings.harvest_candidates` takes as
    rooted in a prxref comment and closed as won't fix. The TOML goes to
    stdout, or to ``--out``; prxref never writes it into the repository.
    An unrecognised URL or an unwritable ``--out`` is a configuration error
    (exit 2); a forge failure prints ``error: ...`` and exits 1.
    """
    from prxref.learnings import harvest_candidates, render_toml

    ref = detect_forge(args.pr_url)
    if ref is None:
        print(f"configuration error: --pr-url: unrecognised PR URL {args.pr_url!r}", file=sys.stderr)
        return 2
    try:
        threads = make_forge(ref).list_threads(ref)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - a forge failure is reported, not raised
        print(f"error: cannot read threads of {args.pr_url}: {exc}", file=sys.stderr)
        return 1
    text = render_toml(harvest_candidates(threads, args.pr_url), args.pr_url)
    if args.out:
        try:
            Path(args.out).write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"configuration error: --out: cannot write {args.out!r}: {exc}", file=sys.stderr)
            return 2
        return 0
    sys.stdout.write(text)
    return 0


def _cmd_release_notes(args: argparse.Namespace) -> int:
    """Print release notes for the PRs merged in ``--since..--until`` of ``--repo`` (#45).

    Commits come from ``git log`` in the local checkout, the PR number from
    each commit's merge or squash shape, and each bullet's excerpt from
    prxref's summary comment, read through the forge's ``get_summary``. No
    LLM call is made and nothing is written to the forge. A PR whose summary
    cannot be read, or has none, keeps its title alone; every such fallback
    and the count of commits naming no PR go to stderr. An unknown
    revision, a checkout that is not a git repository, an unrecognised or
    ambiguous URL flag, or an unwritable ``--out`` is a configuration error
    (exit 2, naming the flag). Every other outcome exits 0.
    """
    from prxref import release_notes as rn

    try:
        base = rn.pr_url_base(pr_url_base=args.pr_url_base, repo_url=args.repo_url)
        commits = rn.read_commits(args.repo, args.since, args.until)
        prs, without = rn.merged_pull_requests(commits)
        read_summary = None
        if prs:
            ref = detect_forge(f"{base}{prs[0].number}")
            read_summary = getattr(make_forge(ref), "get_summary", None) if ref else None
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    bodies = {c.sha: c.body for c in commits}
    notes = rn.build_notes(prs, base, read_summary, bodies=bodies)
    notes.commits_without_pr = without
    text = rn.render(notes.entries) or "No merged pull requests in this range.\n"
    for number, reason in notes.fallbacks:
        print(f"release-notes: #{number}: fallback to the commit subject ({reason})", file=sys.stderr)
    print(
        f"release-notes: {len(notes.entries)} pull requests, {notes.summaries_found} prxref "
        f"summaries, {len(notes.fallbacks)} fallbacks, {without} commits naming no pull request",
        file=sys.stderr,
    )
    if args.out:
        try:
            Path(args.out).write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"configuration error: --out: cannot write {args.out!r}: {exc}", file=sys.stderr)
            return 2
        return 0
    sys.stdout.write(text)
    return 0


def _webhook_release_note_handler(url: str, title: str) -> None:
    """Append one merged PR to the ``PRXREF_RELEASE_NOTES_FILE`` draft (#45); never raises.

    The bullet is built from ``title`` (the PR title in the merge webhook)
    and, when the forge can read it, prxref's summary comment on the PR;
    a summary read that fails leaves the title alone. A PR already in the
    draft is skipped. Nothing is posted to the forge. Any failure, the
    draft write included, is logged at ERROR and swallowed.
    """
    from prxref import release_notes as rn

    try:
        path = load_config()["release_notes_file"]
        if not path:
            return
        ref = detect_forge(url)
        if ref is None:
            logger.error("release notes: %s is not a pull request URL", url)
            return
        summary = None
        read_summary = getattr(make_forge(ref), "get_summary", None)
        if read_summary is not None:
            try:
                summary = read_summary(ref)
            except Exception as exc:  # noqa: BLE001 - a failed read is a fallback bullet
                logger.warning("release notes: summary read failed for %s: %s", url, exc)
        entry, _ = rn.entry_for(ref.number, title or f"PR #{ref.number}", url, summary)
        if rn.append_to_draft(path, entry):
            logger.info("release notes: added #%d to %s", ref.number, path)
        else:
            logger.info("release notes: #%d is already in %s", ref.number, path)
    except Exception as exc:  # noqa: BLE001 - the daemon never dies over a draft file
        logger.error("release notes: could not record %s: %s", url, exc)


def _config_value_text(value: Any) -> str:
    """One ``config check`` text value: JSON for a list or dict, ``str`` otherwise."""
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value)


def _cmd_config_check(args: argparse.Namespace) -> int:
    """Validate the config ``review`` would use and print every setting with its source (#38).

    The file is resolved exactly as ``review`` resolves it, then the full
    :func:`prxref.config.load_config_with_sources` runs, so the environment
    is validated too. The rules files, the ticket file and the prompts
    directory are then opened as ``review`` opens them
    (:func:`prxref.review_inputs.load_path_inputs`), so an unusable one fails
    here with the message ``review`` would print, naming the config file key,
    the variable or the flag that supplied its path. A ``ConfigError``
    prints ``configuration error: ...`` on stderr, nothing on stdout, and
    exits 2; otherwise the exit is 0.

    Each ``_DEFAULTS`` key is reported, sorted, with its source:
    ``default``, ``file`` or ``env <NAME>``. A credential is never printed:
    its value reads ``<set>`` when non-empty and ``<unset>`` otherwise.

    Text output is ``config file: <path>`` (or ``none``), one
    ``<key> = <value>  (<source>)`` line per key (lists and dicts as JSON,
    anything else by ``str``), then ``ok``. JSON output is one object,
    ``{"config_file": <path or null>, "values": {key: {"value", "source"}}}``.
    """
    try:
        path = _resolve_config_file(args)
        cfg, layers = load_config_with_sources(config_file=path)
        load_path_inputs(cfg, layers, config_file=path, loaders=_path_loaders())
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    display = None if path is None else _display_path(path)
    values: dict[str, dict[str, Any]] = {}
    for key in sorted(_DEFAULTS):
        value = cfg[key]
        if _ENV_ONLY_REASONS.get(key) == "credential":
            value = "<set>" if value else "<unset>"
        values[key] = {"value": value, "source": layers[key]}
    if args.format == "json":
        print(json.dumps({"config_file": display, "values": values}, default=str))
        return 0
    lines = [f"config file: {display if display is not None else 'none'}"]
    lines.extend(
        f"{key} = {_config_value_text(row['value'])}  ({row['source']})"
        for key, row in values.items()
    )
    lines.append("ok")
    _print_lines(lines)
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point dispatching ``review``, ``reply``, ``serve``, ``eval <action>``,
    ``trace render``, ``prompts export``, ``config check``,
    ``gate <action>``, ``learnings harvest``, ``release-notes``, or ``--version``."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stderr,
    )

    if getattr(args, "version", False):
        print(prxref.__version__)
        return 0

    if args.command == "review":
        return _cmd_review(args)
    if args.command == "serve":
        return _cmd_serve(args)
    if args.command == "reply":
        return _cmd_reply(args)
    if args.command == "eval":
        if args.eval_command is not None:
            return _cmd_eval(args)
        parser.print_help(sys.stderr)
        return 2
    if args.command == "trace":
        if args.trace_command == "render":
            return _cmd_trace_render(args)
        parser.print_help(sys.stderr)
        return 2
    if args.command == "prompts":
        if args.prompts_command == "export":
            return _cmd_prompts_export(args)
        parser.print_help(sys.stderr)
        return 2
    if args.command == "learnings":
        if args.learnings_command == "harvest":
            return _cmd_learnings_harvest(args)
        parser.print_help(sys.stderr)
        return 2
    if args.command == "release-notes":
        return _cmd_release_notes(args)
    if args.command == "config":
        if args.config_command == "check":
            return _cmd_config_check(args)
        parser.print_help(sys.stderr)
        return 2

    if args.command == "gate" and args.gate_command:
        from prxref.gate.serve import run_command

        return run_command(args)

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover - exercised as a subprocess
    # Without this, ``python -m prxref.cli review ...`` imports the module,
    # runs nothing, and exits 0 — indistinguishable from a review that
    # succeeded silently. The console script (``prxref``) always called main();
    # the module path now agrees with it, exit code included.
    sys.exit(main())
