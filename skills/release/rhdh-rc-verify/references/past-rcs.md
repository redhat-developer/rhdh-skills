# Past RCs: what went wrong, and what it looks like in the data

Read this before calling a failure a product bug, and before telling someone an
RC is clear. Every item below happened on a real release candidate.

## Defects the RC process itself produced

**The chart bundled a stale catalog index (2.1.0 RC1).** The RC chart pinned an
index built twenty days earlier, so every Helm run installed a plugin set that
had nothing to do with the candidate. Nothing in the nightlies failed; the
coverage simply tested the wrong thing. This is why preflight compares the chart's
`catalogIndex.image.digest` with the announced index digest and treats a
difference as blocking.

**Plugin images carried no Red Hat GPG release signature (2.1.0 RC2).** Every
dynamic-plugin pull failed with `A signature was required, but no signature
exists`. The signature is a property of the built plugin images, not of the hub,
so the failure appears in `install-dynamic-plugins` init containers across every
platform at once. One cluster failing this way everywhere is a plugin build
problem, not an install problem.

**One OCP version's IIB shipped an older bundle (2.1-v4.20).** The `-v 4.20`
catalog resolved to a bundle from an earlier build while the other versions had
the RC. A single versioned job failing while its siblings pass is this shape;
check `RHDH operator install:` / CSV output rather than assuming a code defect.

**Bundle and chart respins after the announcement (2.1.0 RC4).** The bundle moved
from `2.1-90` to `2.1-104` with no content change, so nightlies triggered after
the respin report a newer build than the announcement. Report `newer` and ask the
release owner whether the respin was intended; do not call it a coverage failure.
The same announcement's chart can be re-pushed onto the same tag, which is exactly
the `tag-moved` preflight state.

**The catalog index was re-pushed after the announcement (2.1.1 RC1).** The
announcement pinned `plugin-catalog-index@sha256:b343353b…` on build `2.1-134`.
About sixteen hours later the same tag was pushed again and resolved to
`sha256:7c35abc8…`; the announced digest still existed. A retrigger by tag would
have tested `7c35abc8`, not the RC, while a nightly that ran before the re-push
proved the real one. The `2.1.1` tag was created after the RC and points at yet
another build (`641133f4…`), so it is not a substitute. This is what `tag-moved`
looks like when it matters: preflight resolves the tag, and `plan --preflight`
refuses every job whose overrides pin it. rhdh CI cannot take a digest override
for the index today — `CATALOG_INDEX_IMAGE` is split on `:` — so a tag-pinned job
cannot be made to test the announced build.

**The operator nightly did not run on RC day (1.10.9).** The operator nightly is
scheduled per stream, not per candidate, so a candidate announced after the
scheduled run has no operator coverage at all. Trigger it with
`/rhdh-prow-trigger`; a `not-run` row for an operator job on an RC day is usual.

**1.10 → 2.1 operator upgrade breaks operator-managed PostgreSQL 15 data.** The
2.x operator ships the PostgreSQL 18 image, which cannot start on a 15 data
directory. This is expected and is deliberately not exercised by the upgrade
nightly; do not treat a manual upgrade attempt that hits it as a new bug.

## Infra and test noise that repeats every cycle

Separate these from product findings before reporting:

- **RDS secret rotation** — the nightly loses its database credentials mid-run
  and every test after that point fails with authentication errors.
- **A shared Azure database between parallel jobs** — two runs write to the same
  database and corrupt each other's fixtures; failures appear in bursts across
  otherwise-unrelated tests.
- **The shared Keycloak cluster being down** — authentication-dependent tests
  fail together while everything else passes.
- **AKS/EKS cluster setup failures** — the job dies before deploying RHDH. There
  is no `Using image:` line at all, which is the tell: nothing was tested.
- **Two-hour timeouts** — a long suite hits the job limit; the log has no failure,
  only truncation.
- **PostgreSQL startup flakes** — the deployment never becomes ready and the
  suite fails at the first request.
- **Localization e2e seeding** — the locale projects fail while every other
  project passes in the same run.

The shared-cluster rules are operational, not noise: GKE and OSD-GCP each own one
cluster, so a second job started while one runs fails for reasons that have
nothing to do with the candidate.

## What the registry does to old builds

**Old CI tags are garbage-collected, history included (rhdh-hub-rhel9:1.4-100).**
The tag, its digest, and its tag history are all gone: `/tag/?specificTag=` can
return nothing at all. That is the `pruned` preflight state, and it is different
from a wrong announcement (`missing`), where the announced digest still exists. A
pruned candidate cannot be verified by anything in the registry — a retrigger
only proves the tag is still absent.
