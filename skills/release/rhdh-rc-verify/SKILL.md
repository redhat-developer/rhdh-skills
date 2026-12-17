---
name: rhdh-rc-verify
description: >-
  Verifies a Red Hat Developer Hub release candidate end to end: parse the RC
  announcement bot message, resolve every announced quay.io/rhdh digest and read
  the RC Helm chart, classify which nightly Prow jobs actually tested that build,
  list the required jobs still missing with ready /rhdh-prow-trigger inputs, check
  the release plugin sanity and catalog index sanity runs, and drive the RC Helm
  and Operator smoke test. Use for "verify the RC", "release candidate
  verification", "RC 2.1.1 is available + ready for testing", "check which
  nightlies picked up the RC", "did the nightlies test the RC", "is the RC
  covered", or a pasted message from #forum-rhdh-releases. Covers coverage gaps,
  GitHub sanity checks, and the Slack reply draft.
compatibility: >-
  Python 3.9+ and uv; the gh CLI for the GitHub sanity checks; an OpenShift
  cluster for the smoke test.
---

# RHDH release candidate verification

An RC is announced in Slack with the digest of every image and chart it ships.
This skill answers the question the release owner actually has: **did the
automated coverage test that build, and what is still missing?**

Everything through the plan is read-only. Triggering a job, commenting on the
sanity issue, and dispatching a workflow are writes and go through `/mutation-gate`.
The skill never posts to Slack: it hands the user a draft.

Run every command from this skill's directory. `scripts/rc_verify.py` is the
whole deterministic path — parsing, Quay resolution, Prow log reading, required
job sets, and GitHub checks. Do not re-derive any of it by hand.

## Route

| Situation | What to load or run |
|---|---|
| Any RC verification | `scripts/rc_verify.py`, in the order below |
| Interpreting a surprising result | `references/past-rcs.md` |
| A gap must be filled by a job run | `/rhdh-prow-trigger` with the plan's inputs |
| The candidate needs the manual smoke | `/rhdh-smoke-tests` |
| About to write anything external | `/mutation-gate` |
| The Slack reply draft | `/prose-editing` (Slack register) |

Read `references/past-rcs.md` before you call a failure a product bug. It carries
the defects past RCs actually shipped with, the respins that make a nightly look
"newer" than the announcement, and the infra noise that repeats every cycle.

## Step 1 — Get the announcement

**Ask the user to paste the whole message.** Do not read Slack, and do not
reconstruct it from Quay tag lists: the announcement is the only record of which
digest the release owner declared.

The message comes from `#forum-rhdh-releases` and looks like this (formatting
drifts — bold with `*`, italic with `_`, emoji, code spans, and Slack links all
appear):

```text
*:announcement: 2.1.1 RC1 is available + ready for testing :announcement:*
*Quay Images:*
quay.io/rhdh/rhdh-hub-rhel10@sha256:6598... (2.1-169)
quay.io/rhdh/chart@sha256:5693... (2.1-258)
quay.io/rhdh/plugin-catalog-index@sha256:b343... (2.1-134)
*Helm Chart Installation:*
./install.sh 2.1-258-CI --namespace rhdh-2-1-1-rc1
```

If the paste is partial — no version line, or no Quay image list — ask again.
A half announcement produces a half verification, and guessing the rest defeats
the point of pinning digests.

## Step 2 — Parse

```bash
uv run scripts/rc_verify.py parse --file /tmp/rc.txt > /tmp/rc.json
```

The JSON is the input to every later step. Read these fields and state them back
to the user before going further:

| Field | Meaning |
|---|---|
| `version`, `stream`, `kind` | `2.1.1` / `2.1` / `z-stream`; a `.0` patch is a `y-stream` |
| `branch` | `release-2.1` — the only branch whose jobs can be verified |
| `rc` | the RC ordinal, `null` when the headline omits it (common for 1.10) |
| `components` | `hub`, `operator`, `operator-bundle`, `catalog-index`, `must-gather`, `rag-content` with digest and build tag |
| `chart` | `2.1-258-CI`, the namespace from `install.sh`, and the chart digest if the message lists one |

`null` is an answer. A missing RC ordinal or chart digest is not a parse failure;
carry it forward and say so.

## Step 3 — Preflight the announced digests

```bash
uv run scripts/rc_verify.py preflight --announcement /tmp/rc.json
```

This resolves every announced tag through the anonymous Quay registry API,
records each image's per-architecture child digests, reads the chart's
`values.yaml` out of the Helm OCI layer, and checks whether the chart pins the
announced catalog index.

| `state` | What it means | What to do |
|---|---|---|
| `match` | the tag resolves to the announced digest | continue |
| `tag-moved` | the tag resolves elsewhere but the announced digest still exists | warning: say which build is on the tag now, and keep going — the chart's own values decide what a Helm run tests |
| `mismatch` | the tag moved and the announced digest is gone | stop; ask the release owner whether the announcement was superseded |
| `missing` | the tag does not exist | stop; the announcement is wrong or the build was pruned |
| `unknown` | the request failed or the message carried no digest | report `unknown`, never a guess |

`chart.pins_announced_index` is the one that bites. A chart that pins a stale
index means every Helm nightly tests a different plugin set than the RC promises,
and the app looks verified while it is not. If it is `false`, stop and report it
as a blocking finding with both index digests.

A chart digest that is an OCI index while the tag is a plain Helm manifest is
normal: report `tag-moved` as a note, not a failure.

## Step 4 — Scan the nightly coverage

```bash
uv run scripts/rc_verify.py scan --announcement /tmp/rc.json \
  --since 2026-12-16T00:00:00Z > /tmp/scan.json
```

`--since` defaults to four days back; pass an ISO 8601 time to widen or narrow
the window (the RC announcement date is the useful choice). `--repo rhdh|overlays|both`
narrows the scan, `--max-runs` bounds the runs read per job, and
`--format table` prints the coverage table instead of JSON.

The scan reads, per configured job on the branch: the Prow job history, the
run's `prowjob.json` for Gangway overrides, and the step build log from the
public results bucket. It then classifies each component.

| Run verdict | Meaning |
|---|---|
| ✅ `rc` | every required component proved the announced build |
| ◐ `partial` | coverage is incomplete or mixed: a required component left no evidence, or the builds differ |
| ⏩ `newer` | every required component was proven, and the run used a later build of the stream |
| ❌ `older` | every required component was proven, and the run used an earlier build |
| ❔ `unverified` | the log carried nothing that identifies a build |
| ⏳ `running` | no result yet |
| ⛔ `not-run` | the job has no run inside the window |

`newer` and `older` describe a complete picture, so a run missing evidence for a
required component is `partial` no matter how old or new the parts it did prove.

The job verdict is the best run in the window, so one good RC run covers a job
that later moved on. A run still in flight is reported separately and never
counts as coverage.

Read the evidence, not just the icon:

- `hub=rc(65985a07)` — the manifest-list digest matched, or one of its children did.
- `catalog-index=rc(2.1@tag-history)` — the job logged only the floating `2.1`
  tag, and Quay's tag history says that tag pointed at the RC index when the log
  line was written. A floating tag is resolved this way; the `@tag-history`
  suffix marks it as derived rather than logged. When the tag moved during the
  run and the log carried no timestamp, the evidence stays `unknown`: the pull
  time is unknowable, and a guess would be worse than a gap.
- `chart=older(2.1-256-CI)` with RC images — a real and common result: the
  floating `2.1` hub tag had already moved to the RC while the chart still
  pointed at the previous build.
- `operator` absent from an operator job — the run predates the operator CI
  change that logs `RHDH operator install: operator=… bundle=…`. `csv=2.1.1` is
  a hint that the RC CSV installed, not proof of the digest. Whether an
  unverified operator component is acceptable is the release owner's call: say
  what is missing and let them decide instead of passing or failing it yourself.

Do not treat `FAILURE` as "not tested". A failed run still proves which build
failed, and triage needs that. The plan requires a `SUCCESS` for coverage.

## Step 5 — Turn the scan into a required-job plan

```bash
uv run scripts/rc_verify.py plan --announcement /tmp/rc.json --scan /tmp/scan.json
```

The required set depends on the stream:

- **y-stream** (`x.y.0`): every configured nightly on the branch, both
  repositories. A new minor ships every platform.
- **z-stream**: the OCP Helm, OCP Operator, and Helm upgrade chains, the overlay
  Helm nightly (and the overlay Operator nightly when the branch configures it),
  plus one managed-Kubernetes Helm run and one managed-Kubernetes Operator run.
  AKS and EKS are interchangeable — a green run on either covers the group, so
  the plan prints the group's default (`aks-helm`, `eks-operator`) as the job to
  re-run.

Every row carries the exact `/rhdh-prow-trigger` input that pins this candidate:

```text
rhdh:     --job <full name> --image-repo rhdh/rhdh-hub-rhel10 --tag 2.1-169 \
          --catalog-index-image quay.io/rhdh/plugin-catalog-index:2.1-134 \
          --chart-version 2.1-258-CI
overlays: --job <full name> --catalog-index-image quay.io/rhdh/plugin-catalog-index:2.1-134
```

Operator jobs cannot be pinned to the RC operator build: they install the newest
`-v x.y` IIB and the image override only pins the hub. Say that when you report
an operator gap instead of implying the run will exercise the announced operator.

`partial-only` is not a pass. Ask the user whether the unverified component is
acceptable before counting that job as covered. The plan also fails closed: a
scan that found no jobs, or a branch with no configured nightly, produces
`"ok": false` with a problem note rather than an empty plan that reads as done.

## Step 6 — Fill the gaps (a write)

For each missing or insufficient requirement, invoke `/rhdh-prow-trigger` with
the plan's inputs. That skill owns the preview, the execution, and the
authentication; do not reimplement its flags.

Under `/mutation-gate`, state for each job: the full job name, the exact command,
that the run consumes CI compute and a test cluster, and that stopping the client
does not cancel the job. Then get approval and execute.

- Never start a second GKE or OSD-GCP job while one is running: each shares one
  cluster. The plan marks those rows.
- Do not re-trigger a job whose row says a run is in flight; wait for it.
- An override only pins what the job honors: an overlay job takes the catalog
  index but not the chart or hub, and no override pins the operator build. Re-scan
  after a run and read its log lines rather than assuming the override took effect.

## Step 7 — GitHub sanity checks

```bash
uv run scripts/rc_verify.py sanity --announcement /tmp/rc.json
```

Two independent checks live in `rhdh-plugin-export-overlays`:

- **Release plugin sanity** — bot result comments on issue 4557, each naming the
  chart, hub image digest, and catalog index digest it installed every plugin
  from. The newest result for the RC chart must show matching digests; a `passed`
  with a different digest is a mismatch, not a pass.
- **Catalog index sanity** — a nightly (and dispatchable) workflow that boots
  every package the index declares. A `verified` means a run pinned the announced
  index digest or its child.

Both are gated writes when you need them: a `/sanity <chart>` comment on issue
4557 (org members only), and a `workflow_dispatch` with the index digest. Preview
them through `/mutation-gate` like any other external write. Neither exists
below the 2.1 harness; for 1.10 report "not available for this stream" instead of
a gap.

## Step 8 — The smoke test

The Prow nightlies and the GitHub checks are automated. The RC also needs the
manual Helm and Operator chain, which needs a cluster:

- Ask for a cluster: DM cluster-bot in Slack (for example `launch 4.22`) or order
  one at <https://catalog.demo.redhat.com>. Ask for its console URL and
  credentials if `oc` is not already logged in.
- One cluster per stream. Sharing a cluster between a 1.10 and a 2.1 operator
  install breaks the 2.1 chain.
- Then invoke `/rhdh-smoke-tests` with: the RC version and stream, the RC chart,
  the previous GA, and the announced catalog index **by digest** as
  `INDEX_IMAGE` — the `registry.access.redhat.com` tag does not exist until GA.

Report the smoke as its own row. Never infer it from the Prow results.

## Step 9 — Report

Use the coverage table the scan prints (`--format table`), plus the sanity and
smoke rows:

```text
| Status | Job                        | Run result | Evidence                                            | Link |
|:-------|:---------------------------|:-----------|:----------------------------------------------------|:-----|
| ◐      | rhdh/e2e-ocp-helm-nightly  | SUCCESS    | hub=rc(65985a07) catalog-index=rc(68a14386) chart=older | ...  |
```

Then, in prose:

1. What is verified (digests that matched, chart pin, sanity results).
2. What is not, and what would prove it — name the job and the exact trigger.
3. Failures split into product bugs, RC-blocking evidence, and known infra noise
   from `references/past-rcs.md`. Do not bury a real product failure under noise,
   and do not promote a flake into a blocker.
4. A short Slack thread reply draft for `#forum-rhdh-releases`, written for the
   release owner to post. Run it through `/prose-editing` once with the Slack
   register. The user posts it; this skill never does.

## Gotchas

- The announcement is the source of truth, not the Quay tag list. Tags move;
  digests in a pasted message are what the release owner declared.
- Resolve `-CI` correctly: the announcement's `2.1-258` is the chart version
  `2.1-258-CI` on Quay and in `helm --version`.
- A floating tag (`2.1`, `next`) names no build on its own. It is only evidence
  once the tag history puts a digest under it at the moment of the log line, and
  a tag that moved inside the run without a line timestamp stays `unknown`.
- `test-platform-results` returns 403; the public bucket is
  `test-platform-results-public`.
- Do not chain `/rhdh-prow-trigger` runs to "save time" on a shared cluster.
- Do not call an operator gap a coverage failure when the run simply predates the
  operator digest logging. Report it as unverified and let the release owner
  accept or re-run it.
- A scan or plan that could not read the job list reports a problem and
  `"ok": false`. Never read an empty table as "nothing to verify".

## Completion

Verification is complete when all of the following hold:

- [ ] The pasted announcement was parsed and its version, stream, RC ordinal, and
      chart build were stated back to the user.
- [ ] Preflight resolved every announced Quay component, and every `tag-moved`,
      `mismatch`, `missing`, or `unknown` was reported with its digest pair.
- [ ] The chart's pinned catalog index was compared with the announced index, and
      a mismatch was raised as a blocking finding.
- [ ] The scan covered every configured nightly on the branch since the chosen
      window, and every job has a verdict, including `not-run` rows.
- [ ] The plan lists every required job for the stream with a status and, for
      each gap, the exact `/rhdh-prow-trigger` input to fix it, or reports
      `"ok": false` with the reason the job list could not be read.
- [ ] Floating-tag evidence was resolved through tag history where possible, and
      anything left `unknown` was explained rather than assumed.
- [ ] Both GitHub sanity checks were reported, or reported as unavailable for
      this stream.
- [ ] The smoke test was either run through `/rhdh-smoke-tests` with a cluster, or
      explicitly reported as not run and why.
- [ ] Each failed run is triaged as product, candidate, or known infra noise, with
      the evidence line that justifies the call.
- [ ] A Slack reply draft passed through `/prose-editing` once and was handed to
      the user; nothing was posted.
- [ ] Every external write went through `/mutation-gate` and was reported per
      operation, including the ones that were skipped.
