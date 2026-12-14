# Fields, Labels, Links, Components & Priorities

## Custom Fields

| Field | ID | Type | Notes |
|-------|-----|------|-------|
| Team | `customfield_10001` | `atlassian-team` | JQL-filterable as `Team[Team] = "<cloud id>"` — the team's directory **id**, not its name (a name match silently returns 0). Emptiness: `Team[Team] is EMPTY` / `is not EMPTY`. Read a team's id from any member issue's view (`customfield_10001.id`). Without the id, fetch all and filter by `.name` in post-processing. Returns complex object in JSON: `{id, name, title, avatarUrl, isShared, ...}` |
| Size | `customfield_10795` | dropdown | T-shirt sizing: XS, S, M, L, XL. Returns `{value: "M"}` in JSON. |
| Story Points | `customfield_10028` | number | Primary estimation field. |
| DEV Story Points | `customfield_10506` | number | Inconsistently populated. |
| QE Story Points | `customfield_10572` | number | Inconsistently populated. |
| DOC Story Points | `customfield_10510` | number | Inconsistently populated. |
| Epic Link | `customfield_10014` | issue key | Legacy field — prefer `parent` for new hierarchy. |
| Parent Link | `customfield_10018` | issue key | Links Epic → Feature cross-project. |
| Sprint(s) | `customfield_10020` | array | Array of sprint objects with `name`, `state`, `startDate`, `endDate`. Not available via `--fields` — use `--json`. |
| Release Note Type | `customfield_10785` | dropdown | Full option set, read from RHDHBUGS create-meta 2026-12-09: Bug Fix, CVE - Common Vulnerabilities and Exposures, Deprecated Functionality, Developer Preview, Enhancement, Feature, Known Issue, Rebase, Removed Functionality, Technology Preview, Unspecified Release Note Type - Unknown, Release Note Not Required. Match values exactly — `CVE` and `Tech Preview` are rejected; the real names are the long forms. |
| Release Note Text | `customfield_10783` | textarea (ADF) | Actual release note content. Should be populated when RN Type is customer-facing. Documented in the release-note path of `/rhdh-feature-docs`; `/rhdh-jira-update` performs the write. |
| Acceptance Criteria | `customfield_10718` | textarea | **Almost always null.** Check description and comments instead for "Requirements", "Acceptance Criteria", or bullet-style criteria. |
| Feature Status | `customfield_10807` | dropdown | Found on RHDHPLAN Features. Values include `Proposed`. |
| Rank | `customfield_10019` | string | Lexorank ordering. Generally not needed for agent operations. |

### Custom field JQL syntax

Use `cf[ID]` syntax in JQL for custom fields:

```jql
-- Story points empty
cf[10028] is EMPTY

-- Size is set
cf[10795] is not EMPTY

-- Release Note Type missing
cf[10785] is EMPTY
```

## Standard Fields

| Field | JQL Name | Notes |
|-------|----------|-------|
| Fix Version | `fixVersion` | Version targeting. `fixVersion = '1.10.0'` |
| Affects Version | `affectedVersion` | **Required on RHDHBUGS Bug create** — the project createmeta rejects create without it. REST/create payload field is `versions` (e.g. `[{"name": "1.10.0"}]`). Name the RHDH release that exhibits the defect. Not the same as Fix Version. |
| Components | `component` | JQL-filterable: `component = 'Documentation'`. Not available via `--fields` — use `--json`. |
| Parent | `parent` | Native hierarchy: sub-task → parent, epic → feature. `parent = RHDHPLAN-382` |
| Security Level | `level` | Query with `level = "Red Hat Employee"`. REST field name is `security` (not valid JQL). Create rules below. |

### Private issues (Security Level) — create rule (authoritative)

Security Level limits visibility **within** a project. It is not project browse
permission.

| Project | Without Security Level | Set `security` on create when |
|---|---|---|
| RHIDP, RHDHPLAN, RHDHBUGS | **Public** to project browsers | The issue must stay private |
| RHDHSUPP | **Private project** | Optional (user asks, or extra safeguard) |

**Hard rule (public projects):** put `security` on the **create** call. Creating
publicly then restricting exposes the summary and description — do not do that.
If create cannot set `security` when required, **stop**.

Require `security` on create for: user asks private / employee-only; internal or
embargoed security (CVE, vulnerability detail); customer-**identifying** or other
private data that must live on the issue. Case keys and non-identifying context
may stay public (Customer identity below). Prefer keeping identifying detail off
the issue (`RHDH-Customer` + case key) when possible.

Usual level: `"Red Hat Employee"` (`10034`). Other createmeta levels:
`Embargoed Security Issue`, `Red Hat Engineering Authorized`, `Red Hat Partner`,
`Restricted`, `Team` — confirm when not plainly employee-only. No `--security`
flag.

| Pathway | Set at create |
|---|---|
| `acli … create --from-json` | `additionalAttributes.security` |
| MCP `createJiraIssue` | `additional_fields.security` |
| Adapter REST create | `fields.security` |

```json
{
  "projectKey": "RHIDP",
  "type": "Story",
  "summary": "…",
  "description": { "type": "doc", "version": 1, "content": [] },
  "additionalAttributes": {
    "security": { "name": "Red Hat Employee" }
  }
}
```

REST/MCP field shape: `{"security": {"name": "Red Hat Employee"}}` (or
`{"id": "10034"}`). On RHDHBUGS, put `versions` and `security` on the same
create. Omitting `security` leaves the issue public on every pathway.

**Verify before reporting success.** Create receipts and default acli
`search`/`view` JSON omit `security` (private looks public).
`search --fields security` is rejected. MCP `compact`/`evidence` omit it unless
`fields` includes `security`.

```bash
acli jira workitem view KEY --fields '*all' --json
# assert fields.security.name
```

Or JQL `key = KEY AND level = "Red Hat Employee"`. If `security` is null when
required, treat as a privacy failure — do not add more sensitive content.
`security is not EMPTY` fails in acli (parse error) and often returns empty hits
in MCP with no error — use `level`.

`/rhdh-jira-create` enforces this on every private create.

## Labels

Most labels are lowercase and hyphen-separated. Labels are global to the Jira instance. **Exception:** prefer the capitalization `RHDH-Customer` when applying that label (see below).

| Label | Usage |
|-------|-------|
| `demo` | Customer-facing Features/Epics requiring a feature demo. Decided during Feature Exploration — `/rhdh-jira-refine` owns that checklist. |
| `needs-info` | Release planning — needs more information from the feature reporter (Engineering → reporter) |
| `needs-pm` | Release planning — needs product management input |
| `stretch-goal` | Feature-level stretch commitment during release planning; inherited by delivery children during refinement. Pair with the attempted release's Fix Version. See the lifecycle below. |
| `rhdh-testday` | Feature should be tested as part of release test day. Set during Feature Exploration. |
| `quality` | Continuous improvement issues. **Excluded from code freeze release queries** — use this label (not `ci`) to ensure the issue doesn't block a code freeze. |
| `rhdh-n.n-candidate` | Feature is a candidate for release n.n (e.g., `rhdh-2.1-candidate`). **Do not remove without PM approval** — removing this label can silently drop a feature from release tracking. |
| `ci-fail` | Identifies CI failures |
| `must-have` | Documentation team — must-have for release doc plan |
| `nice-to-have` | Documentation team — nice-to-have for release doc plan |
| `RHDH-Customer` | Issues from customer interactions (support cases, engagements). **Preferred capitalization.** Apply this label alone — never also apply `rhdh-customer`. Jira label search is case-insensitive, so both spellings collide in search. |
| `ga-support` | Target support level: GA (generally available) |
| `tp-support` | Target support level: Tech Preview |
| `dp-support` | Target support level: Developer Preview |

### Stretch-goal lifecycle (authoritative)

Use `stretch-goal` during release planning on an RHDHPLAN Feature for smaller, lower-priority work the team expects to fit but does not firmly commit to. Current practice is not a hard workflow gate: make the decision at Feature level, then inherit the label to child Epics and their child issues when the Feature is refined.

A valid Feature-level stretch target has both:

- the `stretch-goal` label;
- the Fix Version for the release being attempted, using the full version name such as `2.2.0`.

The corresponding candidate label omits the patch component: `rhdh-2.2-candidate`.

Fix Version is settable during creation. Do not pass a `--version` CLI flag; use the create dialog or include `fixVersions` in the create payload (`additionalAttributes.fixVersions` for acli JSON, `additional_fields.fixVersions` for MCP, or `fields.fixVersions` for REST). Use the object shape `[{"name": "2.2.0"}]`.

When a stretch goal is deferred:

1. Remove `stretch-goal` from the Feature. For now, do not remove inherited labels from child Epics or descendant issues as part of this step; child-label cleanup is a separate team decision.
2. Keep the existing candidate label so the Feature remains visible as a former candidate.
3. Add the next major release stream's candidate label, such as `rhdh-2.2-candidate`.
4. Move the Feature's Fix Version to that stream's `X.Y.0`, such as `2.2.0`; Jira automation may cascade the change to children.
5. Add a private comment to the Feature with visibility restricted to the group **Red Hat Employee**. State that it is being de-committed from the old release and added for consideration for the new candidate label, and include both versions. Suggested text: ``De-committed from 2.1.0; now candidate for 2.2.0. `stretch-goal` removed, candidate label added for next release, and Fix Version moved.``

Old candidate labels intentionally remain when a Feature moves to a later release.
Release-scoped queries must therefore constrain a candidate-label match to an empty
or current-release Fix Version so a deferred Feature does not appear in both the old
and new releases.

If confidence improves, remove `stretch-goal` and leave the candidate label and Fix Version in place to promote the Feature to a firmer commitment.

### Customer identity in unprotected fields (authoritative)

Do not put customer names or other customer-identifying detail in unprotected fields (summary, description, and other public/default-visibility fields).

**Preferred pattern:**

1. Reference the support ticket / case key (or similar non-identifying handle) in summary/description when needed.
2. Apply a single `RHDH-Customer` label for customer-origin work.
3. Put customer-identifying detail only in comments with appropriate restricted visibility (e.g. RH employee-only) when the project supports security levels — or keep identity out of Jira fields entirely and rely on the support-system link.

**Label rule:** Prefer one `RHDH-Customer` label. Never apply both `RHDH-Customer` and `rhdh-customer`.

This section is authoritative. `/rhdh-jira-create` enforces it before every create, and
`/rhdh-jira-refine` checks it during audits. RHDHSUPP ↔ RHDHBUGS project boundaries live in
`/rhdh-jira-create`.

## Link Types

Match by **name** in `issuelinks`, not by ID.

| Name | Use | Direction | Notes |
|------|-----|-----------|-------|
| Blocks | Yes — dependency tracking | inward: "is blocked by", outward: "blocks" | |
| Depend | Yes — dependency tracking | inward: "is depended on by", outward: "depends on" | |
| Related | Yes — feature-to-epic mapping | bidirectional | For cross-team deps, only include when target is outside RHDHPLAN/RHIDP |
| Cloners | **IGNORE** | — | Noise from cross-release cloning |
| Issue split | Informational only | — | |
| Duplicate | **IGNORE** | — | |

List all available link types with: `acli jira workitem link type`

## Components

Heavily used for filtering, routing, and freeze queries. Components affect Feature Freeze and Code Freeze scope — some components may be excluded from FF/CF.

Query by component: `project = RHIDP AND component = 'Documentation'`

Components are not available via `--fields` on search. Use `--json` to get component data.

### Component Catalog

Full list of RHDH project components with descriptions, grouped by category. Freeze exclusion flags indicate which components are excluded from Feature Freeze (FF), Code Freeze (CF), Post-CF, and Release Notes (RN) queries.

**RHDH Core:**

| Component | Description | Excl FF | CF | Post CF | Excl RN |
|-----------|-------------|---------|----|---------|---------|
| Adoption Insights | Plugin tracking adoption metrics and usage patterns | | | | |
| AI Demo | Demo server showcasing AI capabilities in RHDH | Yes | Yes | Yes | Yes |
| AI Installer | Automated installer for AI-related RHDH components | | | | |
| ai-templates | Software templates for AI/ML workflows and model onboarding | | | | |
| ArgoCD | ArgoCD plugin integration (Roadie version migration) | | | | |
| Authentication | Static auth provider module, dynamic auth provider, service-service auth, SCM auth | | | | |
| Build | Container image builds, Konflux pipelines, and build infrastructure | Yes | | | Yes |
| Bulk Import | Bulk import of repositories and entities into the catalog | | | | |
| Catalog | Backstage software catalog (entity metadata, sources, composability) | | | | |
| Database | PostgreSQL database support, migrations, and compatibility | | | | |
| Dynamic Plugins | Dynamic plugin loading, frontend/backend plugin lifecycle | | | | |
| Dynamic Plugins Factory | Build tooling for producing dynamic plugin artifacts | | | | |
| Event Systems | Internal event bus for cross-plugin communication | | | | |
| Extensions | Extension registry, OCI plugin hosting, and catalog sources | | | | |
| FIPS | FIPS 140-2/140-3 compliance onboarding and validation testing | | | | |
| Gitlab | Gitlab integration (SCM, events, auth provider) | | | | |
| Helm Chart | Helm chart for RHDH deployment on OpenShift/Kubernetes | | | | |
| High Availability | Multi-replica and HA deployment configurations | | | | |
| Homepage | Dynamic homepage plugin and backend | | | | |
| Intelligent-Assistant | AI-powered developer assistant plugin | | | | |
| LDAP | LDAP auth provider and entity ingestion | | | | |
| Localization | i18n and RTL language support | | | | |
| LTS | Long Term Support release stream and lifecycle management | | | | |
| MCP | Model Context Protocol server and AI permissions | | | | |
| model-catalog | AI/ML model catalog plugin for browsing and discovering models | | | | |
| model-registry-bridge | Bridge plugin connecting RHDH to OpenShift AI model registry | | | | |
| msgraph/Azure | Microsoft Graph and Azure AD integration | | | | |
| Mustgather | Diagnostic data collection tool for support case troubleshooting | | | | |
| News Feed | RSS news feed plugin | | | | |
| Operator | OLM-based operator for deploying and managing RHDH on OpenShift | | | | |
| Orchestrator | Serverless workflow orchestration plugin | | | | |
| Overlay | Overlay repository for plugin packaging and export | | | | |
| Permissions | Role-based access control (RBAC) and permission policies | | | | |
| Plugin Development | Plugin SDK, development tooling, and plugin onboarding guides | | | | |
| Quay | Quay container registry plugin | | | | |
| Quickstart | Quickstart plugin for guided setup | Yes | | | |
| RHDH CLI | CLI tooling for plugin export, dependency checks, and scaffolding | | | | |
| RHDH Local | Local development environment for running RHDH on a developer machine | Yes | | | |
| rhdh-ai-external | AI related issues for other stakeholders (RHOAI, etc) | | | | |
| RHEL | RHEL-based container image build and RPM installer | | | | |
| RHOAI Bridge | Integration bridge between RHDH and Red Hat OpenShift AI | | | | |
| Scorecard | Scorecard plugin for project health assessment | | | | |
| Segment | Product telemetry collection and analytics integration | Yes | | | |
| Tekton | Plugin for viewing and managing Tekton pipelines and tasks | | | | |
| Test Framework | Shared test utilities and helpers | Yes | | | Yes |
| Test Infrastructure | Issues related to the team's testing cluster(s) and infra | Yes | | | Yes |
| Topology | Plugin to visualise Kubernetes workloads and relationships | | | | |
| UI | RHDH frontend UI shell, theming, and layout | | | | |
| UX | User experience design, research, and usability | Yes | | | |

**Backstage (upstream):**

| Component | Description | Excl FF | CF | Post CF | Excl RN |
|-----------|-------------|---------|----|---------|---------|
| Actions | Scaffolder actions for software template steps | | | | |
| Audit Log | Audit logging and verification for compliance | | | | |
| Catalog | Backstage software catalog (upstream) | | | | |
| Community Plugin | Track updates to Community Plugin repository | | | | Yes |
| Core Platform & Lifecycle | Backstage core framework, app lifecycle, and platform APIs | | | | |
| Corporate Proxy | Proxy configuration for corporate/enterprise network environments | | | | |
| Event Module | Backstage event module for plugin-to-plugin messaging | | | | |
| Github | GitHub integration (SCM, actions, auth, discovery) | | | | |
| Kubernetes | Kubernetes plugin for cluster and workload visibility | | | | |
| Notifications | Email and in-app notification plugins | | | | |
| On Behalf Of | On-behalf-of (OBO) token delegation for service-to-service auth | | | | |
| Proxy | Backstage backend proxy for forwarding API requests to external services | | | | |
| Redis | Redis caching and session store integration | | | | |
| RHDH Plugin Repo | RHDH-specific plugin repository and distribution | Yes | Yes | Yes | |
| Software Templates | Scaffolder templates for project and component creation | | | | |
| TechDocs | Technical documentation generation and rendering | | | | |
| Upstream & Community | Tracking Backstage contributions | Yes | Yes | Yes | |

**Extension Plugins:**

| Component | Description | Excl FF | CF | Post CF | Excl RN |
|-----------|-------------|---------|----|---------|---------|
| 3rd Party Plugin | Plugins for products not built by Red Hat | | | | Yes |
| 3scale | 3scale API management plugin | | | | |
| ACR | Azure Container Registry plugin | | | | |
| Keycloak Provider | Keycloak auth provider and entity ingestion | | | | |
| Nexus Repository Manager | Nexus Repository Manager plugin | | | | |
| Open Cluster Management | OCM multi-cluster management plugin | | | | |
| Regex | Regex-based entity provider plugin | | | | |
| ServiceNow | ServiceNow integration plugin | | | | |

**Program (non-engineering):**

| Component | Description | Excl FF | CF | Post CF | Excl RN |
|-----------|-------------|---------|----|---------|---------|
| AEM Migration | Adobe Experience Manager to docs-as-code migration | Yes | Yes | Yes | Yes |
| AI | Internal team initiatives leveraging AI for productivity and tooling | Yes | Yes | Yes | Yes |
| Certification | Plugin certification process and compliance verification | Yes | | | Yes |
| Conference | Conference talk preparation, demos, and booth materials | Yes | Yes | Yes | Yes |
| Continuous Improvement | Tracks opportunities to improve team efficiency | Yes | Yes | Yes | Yes |
| Documentation | Downstream product documentation (guides, API refs, release notes) | Yes | Yes | | |
| JTBD | Jobs to Be Done - Doc team | Yes | Yes | Yes | Yes |
| Knowledge | Blogs, articles, KCS artifacts to supplement downstream docs | Yes | Yes | Yes | Yes |
| Performance | Performance and Scaling for RHDH | Yes | Yes | | |
| PQC | Post-quantum cryptography readiness and compliance | Yes | Yes | | |
| Quality | Quality Engineering for RHDH | Yes | | | |
| Release | Release engineering, version management, and GA/z-stream processes | Yes | Yes | | Yes |
| Security | Security related JIRAs & CVEs | Yes | Yes | Yes | |
| Security Tooling | Security tooling like CVE status checker | Yes | Yes | Yes | Yes |
| Serviceability | Surfacing internal diagnostics and catalog health info | Yes | | | |
| Support | Customer support case tracking and engineering follow-up | Yes | Yes | | Yes |
| Team Operations | Scrum ceremonies, team process improvements, and operational tasks | Yes | Yes | Yes | Yes |

### Component Inference

When suggesting components during issue creation or refinement:

1. **Chained from parent:** Inherit the parent Feature's or Epic's components as the starting point
2. **Standalone:** Match keywords in the summary and description against the component catalog above
3. **Validate** the proposed components exist in the target project (RHIDP vs RHDHPLAN have different component sets)
4. **Flag mismatches** — if a component doesn't exist in the target project, suggest the closest match
5. **Confirm** with the user before setting — never auto-set components without confirmation

If the issue involves documentation, set the `Documentation` component. The Doc Epic automation is a
Jira UI action (**Feature → More → Create Doc EPIC from RHDHPlan**) available only for the
`Documentation` component — prompt the user to run it; an agent cannot.

### Component Validation (live)

The component catalog above is maintained manually. Components may be added or renamed in Jira without updating this file. Run the validation script to detect drift:

```bash
python scripts/validate_components.py        # human-readable report
python scripts/validate_components.py --json  # structured output
```

The script compares this catalog against live components in RHIDP and RHDHPLAN. It reports components that exist in Jira but are missing from this file (add them), and components listed here that no longer exist in Jira (remove them).

Note: Jira may contain legacy or duplicate components that were never cleaned up. Not every Jira component needs to be in this catalog — only components that are actively used for issue routing and freeze queries.

`/rhdh-jira-refine` owns the full Feature Exploration checklist that consumes this catalog.

## Priorities

| Priority | Notes |
|----------|-------|
| Blocker | Highest. Used for critical z-stream fixes. |
| Critical | High urgency. |
| Major | Standard priority for most work. |
| Normal | Used in RHDHSUPP. Not a standard Jira default. |
| Minor | Low priority. |
| Undefined | **Most common in RHIDP** (~300 open issues). Hygiene signal — should be set. |

## Hierarchy Model

Three JQL fields for hierarchy with subtly different behavior:

| JQL Field | What It Returns | When to Use |
|-----------|----------------|-------------|
| `parent = KEY` | Native Jira hierarchy (sub-task → task, epic → feature) | **Preferred.** Use for all new queries. |
| `'Epic Link' = KEY` | Legacy field — stories linked to an epic | Use only for older data that hasn't migrated. |
| `parentEpic = KEY` | Similar to Epic Link but slightly different results | Avoid unless specifically needed. |

Safest approach: always use `parent = KEY`.
