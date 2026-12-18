# Snapshot contract

The preview path needs no Jira credentials. The host — an agent with an
authenticated Jira integration, or a runner such as chai-bot — fetches the
data through whatever integration it already has and writes it to a file.
The scanner and the preview executor work offline from that file, exactly
like the snapshot path in `/rhdh-bug-triage`.

Only `--confirm` needs the executor's token file; every other stage runs
from a snapshot.

## Preparing a snapshot

1. Ask the scanner for the fetch spec:

   ```bash
   uv run scripts/scan.py --emit-query --assignee me
   ```

   It prints the JQL, the search request shape, and the field-metadata
   requirement. Scope flags (`--assignee`, `--team`, `--release`, `--jql`,
   `--keys`) select the JQL exactly as a live scan would.

2. Run the query and the field-metadata fetch through the host's
   authorized integration — the Atlassian host adapter, `acli`, or any
   authenticated Jira API access the host already holds.

3. Write the snapshot file:

   ```json
   {
     "schema": 1,
     "generated": "2026-12-16T16:00:00Z",
     "jql": "project in (RHIDP, RHDHPLAN, RHDHBUGS) AND status != Closed AND updated >= -365d",
     "fields": [ { "id": "customfield_10016", "name": "Team", "custom": true, ... } ],
     "issues": [ { "key": "RHIDP-1234", "fields": { ... } } ]
   }
   ```

   - `schema` must be `1`.
   - `generated` is the host's fetch timestamp. Previews are advisory and
     stamped with it; the confirm run rechecks live Jira regardless.
   - `jql` is the **exact** query this snapshot answers. The scan report
     carries it as `scope.jql` and the plan digest is computed over it, so
     a mismatched JQL breaks plan verification on purpose.
   - `fields` is the raw response of `GET /rest/api/3/field`. The scanner
     resolves custom-field IDs by name from it.
   - `issues` is the aggregated search result — every page, full records.
     Request `fields=*all` (or at minimum every field in the fetch spec
     plus all custom fields). A snapshot fetched with a restricted field
     list makes unset fields look blank and produces false findings; the
     scanner warns when standard fields are missing but cannot prove
     coverage, so the host must.

4. Scan offline:

   ```bash
   uv run scripts/scan.py --snapshot snapshot.json \
     --release-calendar /tmp/release-dates.json > /tmp/lint-scan.json
   ```

## Parents

Parent issues power component and priority inheritance. If the snapshot
does not contain a referenced parent, the scan warns and the affected
findings degrade to `choose` (a human picks) instead of `derive`. To get
full inheritance, fetch the missing parent keys — the warning names them —
append those records to `snapshot.issues`, and scan again. Any record in
`issues` is addressable as a parent; the scanned set is whatever the JQL
returned.

## Previewing a plan against a snapshot

The executor accepts the same snapshot for its dry-run:

```bash
uv run scripts/apply.py --plan /tmp/lint-plan.json \
  --scan-report /tmp/lint-scan.json --snapshot snapshot.json
```

No credentials are read. Preconditions, scope checks, field-mapping
validation, and the proposed comment bodies are all evaluated against the
snapshot. `--snapshot` implies dry-run: combining it with `--confirm` is
refused, because a confirmed run must recheck and write against live Jira
through the executor. A planned issue missing from the snapshot fails that
issue closed — refetch the snapshot rather than trusting a partial preview.

## Failure behaviour

A malformed snapshot (wrong schema, missing `jql`, missing field metadata,
missing issues) fails closed with exit code 2 and a message naming the
broken part. There is no fallback to live Jira from the snapshot path: an
invalid snapshot means no scan, not a credential-assisted scan.
