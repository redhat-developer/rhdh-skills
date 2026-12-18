# Configure Jira access

RHDH Jira workflows prefer `acli` for ordinary and bulk reads and supported writes. An authenticated
host Atlassian adapter covers relationship-heavy GraphQL reads and REST-only gaps. The site is
`https://redhat.atlassian.net`.

1. Confirm `acli` is on `PATH`.
2. Have the user create an Atlassian API token in their browser. Pass it directly to `acli`'s
   login; do not print it or read it into conversation.
3. Authenticate the CLI. `--token` reads the token from standard input — it does not prompt,
   and a bare invocation fails with `failed to read token from standard input`. Have the user
   run this in a real terminal (not through an agent's non-interactive shell or `!` command),
   pasting the token at the silent `read` prompt:

   ```bash
   read -rs TOKEN && printf '%s' "$TOKEN" | acli jira auth login --site redhat.atlassian.net --email <email> --token; unset TOKEN
   ```

   This is the supported path. Do not use `acli jira auth login --web` — browser OAuth
   fails against this site.

4. Smoke test with `acli jira project list --recent 1` because `acli auth status` can report a
   false negative for API-token authentication.
5. Keep Jira credentials in the owning CLI's native credential store. Do not create a parallel
   plaintext credential file. If a required REST or GraphQL operation is unavailable through the
   authenticated CLI, configure the host connector through `/setup-rhdh-skills atlassian-mcp` or
   report the capability as unavailable instead of copying credentials into another store.
6. The bundled token-file adapters are the one documented exception to step 5. Skills whose
   scripts do authenticated Jira REST in-process — `/rhdh-jira-lint` (scanner and executor) and
   the Greenhopper paths in `/rhdh-jira-api` — read a token file rather than the CLI session:
   one line in `email:token` form at `JIRA_TOKEN_FILE` if set, otherwise `.jira-token` next to
   the real acli binary, `chmod 600`. Surface this requirement when those skills are installed;
   the same API token from step 2 goes in it. The adapters read it directly and never print it.

The Red Hat Jira cloud ID is `2b9e35e3-6bd3-4cec-b838-f4249ee02432`. Discover another site's ID
from `https://<site>/_edge/tenant_info` rather than copying this value.

Report capability statuses only. The report must not contain emails, credential locations, tokens,
authorization headers, or cookies.
