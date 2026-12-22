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
| A run failed and must be retriggered, acknowledged, or called a blocker | Step 5b, then `/rhdh-jira-api` with the row's JQL |
| The candidate needs the manual smoke | `/rhdh-smoke-tests` |
| About to write anything external | `/mutation-gate` |
| The Slack reply draft | `/prose-editing` (Slack register) |

Read `references/past-rcs.md` before you call a failure a product bug. It carries
the defects past RCs actually shipped with, the respins that make a nightly look
"newer" than the announcement, and the infra noise that repeats every cycle.

## Step 1 — Get the announcement

**Ask the user to paste the whole message** from `#forum-rhdh-releases`. A paste
is the default: the announcement is the only record of which digest the release
owner declared, and it needs no connector.

If the user gives a Slack permalink or message timestamp, or asks you to fetch
it, and a Slack connector is available, read that exact message from channel
`C07EVRDD7KN` with a channel-history or thread read at that timestamp. Keyword
search returns empty text for the bot's announcements, so never search for the
text instead. Read the thread too: respin notes ("bundle respun", "RC2 replaces
RC1") live there and change what is being verified. Quote what you read back so
the user can confirm it is the right message.

The message looks like this (formatting drifts — bold with `*`, italic with `_`,
emoji, code spans, Slack links, markdown tables, and `repo:tag (@sha256:...)`
all appear):

```text
*:announcement: 2.1.1 RC1 is available + ready for testing :announcement:*
*Quay Images:*
quay.io/rhdh/rhdh-hub-rhel10@sha256:6598... (2.1-169)
quay.io/rhdh/chart@sha256:5693... (2.1-258)
quay.io/rhdh/plugin-catalog-index@sha256:b343... (2.1-134)
*Helm Chart Installation:*
./install.sh 2.1-258-CI --namespace rhdh-2-1-1-rc1
```

Do not reconstruct the announcement from Quay tag lists: tags move, and only the
message says which digest was declared. If the paste is partial — no version
line, no hub image, no chart build — never fill the gap from memory or from
Quay. Say what is missing and ask.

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
| `source` | `text` for a parsed message, `normalized` for the fallback below |
| `complete`, `missing`, `warnings` | whether every required part was read, what is absent, and what conflicts |

`null` is an answer. A missing RC ordinal or chart digest is not a parse failure;
carry it forward and say so.

### When the parse is incomplete

`parse` exits 3 and names each missing part on stderr when the message did not
carry everything a verification needs: the hub image with its digest and tag,
the catalog index with its digest and tag (1.9 shipped none, so it is not
required there), and a chart build from the chart image or `install.sh`. The
JSON is still printed, but no later command accepts it.

Read the message yourself, then write the smallest JSON that says what it says
and let `parse --normalized` validate it and derive the rest:

```json
{
  "version": "2.2.0",
  "rc": 3,
  "components": {
    "hub": {"ref": "quay.io/rhdh/rhdh-hub-rhel10", "tag": "2.2-10", "digest": "sha256:..."},
    "catalog-index": {"repository": "rhdh/plugin-catalog-index", "tag": "2.2-5", "digest": "sha256:..."}
  },
  "chart": {"build": "2.2-30", "digest": "sha256:...", "namespace": "rhdh-2-2-0-rc3"}
}
```

```bash
uv run scripts/rc_verify.py parse --normalized /tmp/rc-normalized.json > /tmp/rc.json
```

`--normalized` checks every shape (version, digests, tags, chart build, component
names, `quay.io/rhdh/` refs), reports all problems at once, and prints the same
fields as a text parse with `"source": "normalized"`. **Never guess a digest**:
if the message does not carry one, ask the user. Preflight against Quay is the
factual check once the announcement is complete.

## Step 3 — Preflight the announced digests

```bash
uv run scripts/rc_verify.py preflight --announcement /tmp/rc.json > /tmp/preflight.json
```

This resolves every announced tag through the anonymous Quay registry API,
records each image's per-architecture child digests, reads the chart's
`values.yaml` out of the Helm OCI layer, and checks whether the chart pins the
announced catalog index. Keep the JSON: Step 5 checks every trigger against it.

| `state` | What it means | What to do |
|---|---|---|
| `match` | the tag resolves to the announced digest | continue |
| `tag-moved` | the tag resolves elsewhere but the announced digest still exists | warning: say which build is on the tag now, and keep going — the chart's own values decide what a Helm run tests, and triggers pin the catalog index by digest |
| `mismatch` | the tag moved and the announced digest is gone | stop; ask the release owner whether the announcement was superseded |
| `missing` | the tag does not exist, but the announced digest does or Quay has a record of the tag carrying another build | stop; the announcement names the wrong tag; ask the release owner |
| `pruned` | the tag and the announced digest are both gone, and Quay either has no history for the tag or its history includes the announced digest | stop; Quay garbage-collected the build and this RC cannot be verified any more — ask for a respin |
| `unknown` | the request failed or the message carried no digest | report `unknown`, never a guess |

A `pruned` build is neither a pass nor a re-run: nothing in the registry proves
the candidate any more, so only a new build can be verified. A `tag-moved` build
still exists under its announced digest, so a scan, the smoke, and a catalog
index override can pin it; a hub trigger, which takes a tag, cannot — see Steps 5
and 6.

`problems` holds the findings. `notes` holds what looks odd but is the normal
shape, such as a chart tag proven to be the announced build. `not_checked` lists
the images preflight never resolves — the Red Hat registry images need a login.
Report them as unchecked, never as verified.

`chart.pins_announced_index` is the one that bites. A chart that pins a stale
index means every Helm nightly tests a different plugin set than the RC promises,
and the app looks verified while it is not. If it is `false`, stop and report it
as a blocking finding with both index digests.

A chart digest that is an OCI image index while the tag names a plain Helm
manifest is normal, not a failure: the announced digest is the chart pipeline's
build image, and Helm installs the `-CI` tag. Preflight records the proof in
`chart.same_build`: `child` when the tag is one of the announced index's children,
`unmoved-build-tag` when the tag's Quay history is a single interval and its
`org.opencontainers.image.version` annotation equals the announced chart version,
and `null` when neither holds — a re-pointed tag, a different version annotation,
or an unreadable tag history. A `null` proof blocks a chart trigger unless the
tag already resolves to the announced digest (`match`); see Step 5.

## Step 4 — Scan the nightly coverage

```bash
uv run scripts/rc_verify.py scan --announcement /tmp/rc.json > /tmp/scan.json
```

Leave `--since` out. The window then opens six hours before the earliest Quay
push of the announced hub, catalog index, and chart builds. Nightlies pick a
build up from the floating stream tag as soon as it is pushed, often a day
before the announcement, so the announcement date misses the runs that tested
the RC. The JSON records `pushed`, `since`, and `since_source` (`push-time`,
`flag`, or `default` — four days back when Quay has no push record). Pass
`--since` only to override that. `--repo rhdh|overlays|both` narrows the scan,
and `--max-runs` bounds the runs read per job: the newest run plus the oldest
ones in the window, where the RC runs are. `--format table` prints the coverage
table instead of JSON.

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
that later moved on. Within one verdict, the run that proved more RC components
wins, then a passing run, then the newest. A run still in flight is reported
separately and never counts as coverage.

Read the evidence, not just the icon:

- `hub=rc(65985a07)` — the manifest-list digest matched, or one of its children did.
- `hub=newer(...)` — the digest belongs to a later build. The build number comes
  from Quay's tag history, including a build tag that was later re-pointed to a
  respin.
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
uv run scripts/rc_verify.py plan --announcement /tmp/rc.json --scan /tmp/scan.json \
  --preflight /tmp/preflight.json > /tmp/plan.json
```

The plan lists **every** configured job the scan read on the branch, each with
`relevant`. Relevance depends on the stream:

- **y-stream** (`x.y.0`): every configured nightly on the branch, both
  repositories. A new minor ships every platform.
- **z-stream**: the OCP Helm, OCP Operator, and Helm upgrade chains, the overlay
  Helm nightly (and the overlay Operator nightly when the branch configures it),
  plus one managed-Kubernetes Helm run and one managed-Kubernetes Operator run
  (`k8s-helm`, `k8s-operator`). AKS and EKS are interchangeable — a green run on
  either covers the group, so the plan prints the group's default (`aks-helm`,
  `eks-operator`) as the job to re-run.
- Everything else is informational (`relevant: false`) and never affects `ok`:
  GKE and OSD-GCP (each owns one shared cluster), the OCP version matrix, FIPS,
  localization, disconnected, the 1.10 auth-providers jobs, and the overlays
  `-osl-rc` chain, which is manual-only and never appears in a nightly scan. Do
  not silently drop a job, and do not count one you are unsure about: ask the
  user whether it should count.

`--format table` prints one row per job with a Relevant column; informational
rows are marked `no · informational`. `/tmp/plan.json` carries the same list as
`jobs`, keyed by `repo` and `name`, with `relevant`, `group` (`k8s-helm`,
`k8s-operator`, or null), `status`, `verdict`, `result`, `url`, and `running`
(a run still in flight, or null). Only relevant jobs count toward `"ok"`.

`status` is `ok`, `partial-only`, or `missing`. For a group member it is the
group's status, so a green AKS run answers for a `not-run` EKS row; that member's
own `verdict` still says it did not run.

Every `required` row carries the exact `/rhdh-prow-trigger` input that pins this
candidate:

```text
rhdh:     --job <full name> --image-repo rhdh/rhdh-hub-rhel10 --tag 2.1-169 \
          --catalog-index-image quay.io/rhdh/plugin-catalog-index@sha256:b343... \
          --chart-version 2.1-258-CI
overlays: --job <full name> --catalog-index-image quay.io/rhdh/plugin-catalog-index@sha256:b343...
```

The catalog index is always pinned by its announced digest, so a re-pushed index
tag cannot send the run at another build. rhdh CI splits the override on its
last `:` and the chart renders `repository@sha256` plus the hex back into the
same reference, which is how the disconnected jobs already pin it. The Operator
path takes the string as-is, and the overlay harness rebuilds the same reference
through the chart. Re-scan after the run and
confirm the log shows the announced index digest; if it does not, report that
the override did not take instead of counting the run.

A trigger is only as good as what it pins. For every gap the plan checks the
pins that job's overrides actually take against the preflight report. A rhdh
Helm job pins the hub tag, the index digest, and the chart version. A rhdh
Operator job pins the hub and the index but not the chart. An overlay job takes
only the index.

- **Hub tag.** If it is not `match`, `trigger.blocked` is `true` and
  `blocked_reason` names the tag, the digest it resolves to now, and the
  announced digest: **a run would test a different build**.
- **Index digest.** It blocks only when preflight cannot show that the announced
  digest still exists: `mismatch`, `pruned`, or `missing` with the digest gone
  too. A missing tag whose announced digest still resolves does not block.
- **Unknown pin.** An `unknown` pin blocks too, with a reason that the pin could
  not be verified: re-run preflight instead of reading it as a moved build.
- **Chart.** Preflight decides. The announced chart digest is the pipeline's
  build image, so the trigger is allowed when `chart.same_build` is `child` or
  `unmoved-build-tag` — the tag was never re-pointed and carries the announced
  version. It is blocked when the tag was re-pointed, the version annotation
  disagrees, or the tag history could not be read.

Never run a blocked command. Without `--preflight` every trigger carries an
`unchecked` warning instead.

`open` lists every reason `ok` is false — each gap with its reason, each blocked
trigger, each problem — keyed `rhdh/<job>` or `overlays/<job>`. A
`partial-only` reason names the components that were not proven, such as
`chart=older` or `operator=no evidence`.

Operator jobs cannot be pinned to the RC operator build: they install the newest
`-v X.Y` IIB, and the overrides pin only the hub and the catalog index. Say that
when you report an operator gap instead of implying the run will exercise the
announced operator.

`partial-only` is not a pass. Ask the user whether the unverified component is
acceptable before counting that job as covered. The plan also fails closed: a
scan that found no jobs, or a branch with no configured nightly, produces
`"ok": false` with a problem note rather than an empty plan that reads as done.

## Step 5b — Triage failures

```bash
uv run scripts/rc_verify.py triage --announcement /tmp/rc.json --scan /tmp/scan.json \
  --plan /tmp/plan.json > /tmp/triage.json
```

Every job whose latest in-window run is not `SUCCESS`, or whose best run failed,
gets a row. A job whose latest run and best run both succeeded is not selected:
the scan already counts it as covered. `--history` sets how many runs behind the
window are read (default 10).

The row is about the run that used the RC — one that proved at least one RC
component. When the latest run failed without using the RC but an earlier RC
run failed too, the row triages the RC run. The latest run's stage goes under
`latest`, and the table prints it as a note under the table.

Each row carries:

- the run, its `stage` and `stage_reason`, and `latest`;
- `failed_tests` (title, file, project, first failure line, `runs`, `recurring`)
  and `flaky_tests`;
- the streak: `consecutive_failures`, `failing_since`, `last_success`,
  `failures_in_history`, `capped`, `causes`;
- `started_with_rc`, `jira`, `hint`, and `reason`.

`capped` means the history window filled without a pass: the streak is at least
that long (`≥` in the table) and began at or before `failing_since`. `causes`
counts how many of the inspected failures had a failing test at all. A streak of
mixed causes is not one recurring bug.

`started_with_rc` is `true` only when the streak began with the first run that
used the RC, and `false` only when it predates it. A streak that began *after*
the RC first ran — the RC ran, then the job broke later — is `null` with
`rc_onset: after-rc`, and the table says `after` rather than `no`. A job whose
logs prove no build at all is compared with the scan's earliest Quay push time:
a streak older than the build is `before-rc`.

`stage` comes from the artifacts, not from the result string:

| Stage | What the artifacts show |
|---|---|
| `test` | a JUnit testcase failed |
| `timeout` | only the entrypoint timeout testcase failed |
| `deploy` | `STATUS_FAILED_TO_DEPLOY=true`; RHDH never became ready |
| `setup` | the RHDH step failed before any test reported a result; the reason quotes the step log's last error line |
| `infra` | a step failed in the pre phase before the RHDH step (`*-mapt-*`, `ipi-install`, cluster claim), the RHDH step left no artifact or its log never showed `Using image:`, or only post steps (gather, alert, teardown) failed |
| `unknown` | the run's artifacts could not be read; a `problems` note says why |

The stage and the step it names come from ci-operator's run log, which records
every step with its phase, including a pod that never started. A failed post
step never counts as "before the RHDH step".

`hint` is a suggestion, never a decision:

- `retrigger` — the run died before the suite judged the build, with a short
  streak.
- `acknowledge-candidate` — the streak predates the RC, and either the same
  tests failed for two or more runs, or the run died before the suite (`infra`,
  `setup`, `timeout`) in a streak of three or more.
- `possible-blocker` — the failures began when the RC first ran.
- `unclear` — anything else, including a long `infra`/`setup`/`timeout` streak
  that did not start before the RC.

Run each row's `jira.jql` through `/rhdh-jira-api`. It searches open and
recently closed `RHDHBUGS` bugs labelled `ci-fail`, newest first, using:

- the full ProwJob name, which names the repository and branch, and which
  tickets carry through the pasted Prow link;
- the bare test name, for rhdh jobs only, because overlay jobs share it;
- the platform phrase;
- up to five failing tests, with their describe block and spec file.

The query has no branch filter, so drop tickets that are about another stream
(`main`, an older `release-X.Y`) before you cite one. The script never talks to
Jira and holds no credential; it only prints the query. Then present **one
table** of every failed job, relevant and informational, with the ticket key and
status:

| Job | Relevant | Stage | Failing for | Recurring | Started with RC | Hint | Ticket |
|---|---|---|---|---|---|---|---|

Then **ask the user, per failure**, which it is:

- **retrigger** — through `/rhdh-prow-trigger` under `/mutation-gate`;
- **acknowledge** — cite the ticket that explains it;
- **blocker** — stop and report it.

Never acknowledge a failure on your own. A persistent failure with no ticket is
a gap: propose a ticket with label `ci-fail` and component `Test Framework` (a
test or locator defect) or `Test Infrastructure` (cluster, deployment, or
timeout), through `/rhdh-jira-create` under `/mutation-gate`. Retrigger a
`possible-blocker` once to confirm it before escalating. Only a relevant job
blocks the RC; an informational failure is reported, not chased.

## Step 6 — Fill the gaps (a write)

For each missing or insufficient **relevant** requirement, invoke
`/rhdh-prow-trigger` with the plan's inputs. That skill owns the preview, the
execution, and the authentication; do not reimplement its flags.

Re-run `preflight` immediately before you trigger: it takes seconds, and a tag
can be re-pushed hours after the announcement. If the re-run disagrees with
`/tmp/preflight.json`, re-plan and treat any `blocked` trigger as a stop, not a
command. A blocked trigger is the registry saying the run would test a different
build, or that the pin could not be verified; an `unchecked` trigger means nobody
has looked. The catalog index is already pinned by digest. The hub is not: the
durable fix is for rhdh CI to take a hub digest override, so a job can be pinned
to the announced hub build instead of a tag. Recommend it when the hub tag has
moved, and do not claim the current flags can do it.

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
manual Helm and Operator chain, which needs a cluster.

```bash
uv run scripts/rc_verify.py smoke-inputs --announcement /tmp/rc.json
uv run scripts/rc_verify.py smoke-inputs --announcement /tmp/rc.json --format env
```

It prints `MODE=rc`, `STREAM`, `TARGET_VER`, `TARGET_CHART` (`X.Y-N-CI`; Quay
carries no bare `X.Y-N` chart tag), `CHART_REF`, `INDEX_TAG`, `INDEX_DIGEST`,
`HUB_DIGEST`, `OPERATOR_DIGEST`, `BUNDLE_DIGEST`, `PREV_GA`, `NEXT_STREAM`, and
`NEXT_GA`, plus notes. The smoke asserts the deployed hub, catalog index,
operator, and source-IIB bundle against these digests; an announcement without
operator images leaves those two empty, and the Operator target row can then be
`⚠️ unproven` at best. The index tag comes from the
index's own announcement line, never from the chart build: 2.1.1 shipped chart
`2.1-258` with index `2.1-134`. It needs an announced catalog index: a 1.9-style
announcement that carries none is out of scope for `smoke-inputs`, so record the
smoke as out of scope instead of inventing an index.

- Ask for a cluster: DM cluster-bot in Slack (for example `launch 4.22`) or order
  one at <https://catalog.demo.redhat.com>. Ask for its console URL and
  credentials if `oc` is not already logged in.
- One cluster per stream. Sharing a cluster between a 1.10 and a 2.1 operator
  install breaks the 2.1 chain.
- Invoke `/rhdh-smoke-tests` with those values plus `CATALOG_REPO` (an
  rhdh-plugin-catalog checkout; `/rhdh-context` resolves it) and the
  `KUBECONFIG` or console URL. The catalog-index check tests `INDEX_DIGEST` when
  the tag was re-pushed, and the chain installs `CHART_REF` + `TARGET_CHART` and
  the moving `-v X.Y` IIB: only the announced digests name the candidate, so a
  smoke pass means those digests were deployed, not just the tags.
- `PREV_GA` is `X.Y.(Z-1)` for a z-stream, so the chain installs the previous GA
  first. It is empty for `x.y.0`, the first GA of a stream: install `TARGET_VER`
  fresh instead of inventing a predecessor.
- `NEXT_STREAM` and `NEXT_GA` stay empty here: the smoke resolves the next
  stream's latest GA itself, and only while it stays in the same major.
- An upgrade from the previous major into a 2.y RC ("1.10.9 → 2.1.1") is the
  smoke's opt-in cross-major chain. Pass `XMAJOR=1` only when the user or
  release owner asks for it. It keeps PostgreSQL 15, and its Operator half
  needs a second cluster.

Report the smoke as its own row. Never infer it from the Prow results. Carry
its `⚠️ unproven` and `IIB moved` rows over as they are: neither verifies the
candidate.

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
- The chart and the catalog index are built separately: 2.1.1 shipped chart
  `2.1-258` with index `2.1-134`. Never derive one build number from the other.
- A hub or catalog-index tag that moved after the announcement is not the
  candidate. Triggers pin the index by digest, so only a hub tag move blocks:
  `plan --preflight` blocks any trigger that pins a moved hub tag, and a
  retrigger from stale preflight tests whatever that tag points at now. The
  chart is different: its announced digest is the pipeline's build image, and an
  un-moved `-CI` tag is the chart Helm installs.
- The RC reaches the nightlies when its builds are pushed, usually before the
  announcement. Let `scan` derive the window from the push time; a window that
  starts at the announcement reads only the runs that already moved on.
- Quay garbage-collects old CI tags and their history together. A `pruned`
  component cannot be verified, and retriggering cannot recover it; only a new
  build can.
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

- [ ] The announcement was parsed (`complete: true`, from text or
      `--normalized`) and its version, stream, RC ordinal, and chart build were
      stated back to the user.
- [ ] Preflight resolved every announced Quay component, and every `tag-moved`,
      `mismatch`, `missing`, `pruned`, or `unknown` was reported with the digest
      pair that explains it (for `pruned`, the tag and digest that are gone).
- [ ] The chart's pinned catalog index was compared with the announced index, and
      a mismatch was raised as a blocking finding.
- [ ] The scan covered every configured nightly on the branch since the chosen
      window, and every job has a verdict, including `not-run` rows.
- [ ] Every configured job was listed with its relevance; only relevant jobs
      counted toward `"ok"`; each relevant gap has a trigger that preflight did
      not block, or the blocked reason, or `"ok": false` with the reason the job
      list could not be read.
- [ ] Preflight was re-run immediately before any trigger, and the triggered
      inputs match that fresh report.
- [ ] Floating-tag evidence was resolved through tag history where possible, and
      anything left `unknown` was explained rather than assumed.
- [ ] `triage` covered every job whose latest in-window run failed or whose best
      run failed, and one table showed all of them — relevant and informational —
      with ticket key and status, failing duration, recurrence, RC onset, and the
      hint.
- [ ] The user answered retrigger / acknowledge / blocker for every failure, and
      no failure was acknowledged without a ticket.
- [ ] A persistent failure with no ticket got an RHDHBUGS proposal with label
      `ci-fail` and the right component, through `/rhdh-jira-create` under
      `/mutation-gate`.
- [ ] A `possible-blocker` was retriggered once to confirm it before escalation.
- [ ] Both GitHub sanity checks were reported, or reported as unavailable for
      this stream.
- [ ] The smoke test was either run through `/rhdh-smoke-tests` with the
      `smoke-inputs` values, `CATALOG_REPO`, and a cluster, or explicitly reported
      as not run and why.
- [ ] Each failed run was triaged from its artifacts — `stage`, failing tests,
      streak — not from the result string, with the evidence line that justifies
      the call.
- [ ] A Slack reply draft passed through `/prose-editing` once and was handed to
      the user; nothing was posted.
- [ ] Every external write went through `/mutation-gate` and was reported per
      operation, including the ones that were skipped.
