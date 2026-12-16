"""Record the furthest evidenced local outcome for every selected issue."""

import hashlib
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlsplit

from .comments import (
    DEFAULT_COMMENT_VISIBILITY,
    comment_footer,
    is_metrics_receipt_name,
    render_adf,
)
from .cycle import render_cycle_index
from .events import required
from .layout import refresh_review
from .model import TRIAGED_LABEL, UNSET_PRIORITIES, as_text, is_docs_team
from .policy import CLOSE_ACTIONS, _linked_text, is_upstream_repository, ref_link


def atomic_write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as target:
        target.write(data)
    Path(target.name).replace(path)


def known_issue_without_fix_version(packet):
    """A Known Issue commits us to a fix, so it needs a fix version to land in."""
    observed = packet.get("releaseNoteFields", {})
    note_type = observed.get("Release Note Type")
    if isinstance(note_type, dict):
        note_type = note_type.get("value")
    return (
        as_text(note_type).strip().casefold() == "known issue"
        and packet.get("fixVersionsEmpty") is True
        and not packet.get("fixVersions")
    )


def upstream_pull_request(url):
    """True for a pull request in a repository RHDH is built on top of."""
    path = urlsplit(url).path.split("/")
    return len(path) > 2 and is_upstream_repository("/".join(path[1:3]))


def release_summary(packet, stage, run):
    if stage == "existing_fix":
        return f"Verified in RHDH {packet['currentRelease']}."
    versions = packet.get("fixVersions", [])
    release = (
        "Jira fix version: " + ", ".join(versions) + "."
        if versions
        else "Exact fix version unconfirmed."
    )
    if stage != "patch":
        return release
    bases, ports, skipped, pending = set(), set(), set(), set()
    published = set()
    for receipt in (run / "02-fixes/events" / packet["key"]).glob("*/proposal.json"):
        proposal = json.loads(receipt.read_bytes())
        if proposal.get("branch"):
            bases.add(proposal["branch"])
        skipped.update(
            item["branch"] for item in proposal.get("backports", []) if item["decision"] == "skip"
        )
        pending.update(
            item["branch"]
            for item in proposal.get("backports", [])
            if item["decision"] == "undetermined"
        )
        ports.update(
            item["branch"]
            for item in proposal.get("backports", [])
            if item["decision"] == "propose"
        )
        published.update(
            item["branch"]
            for item in proposal.get("backports", [])
            if item["decision"] == "propose"
            and (item.get("publication") or {}).get("status") == "published"
        )
    for label, branches in (
        ("Proposed target", bases),
        ("Backport PR opened", published),
        ("Proposed backport", ports - published),
        ("Backport pending assessment", pending - ports),
        ("Backport skipped", skipped - ports - pending),
    ):
        if branches:
            release += f" {label}: " + ", ".join(sorted(branches)) + "."
    return release


def affects_version_plan(packet, row, inputs):
    """Add the release under review to Affects Version/s when triage proved it affected.

    The version comes from current-release validation, never from the report or a
    guess. Existing values stay; the field is planned, not written here.
    """
    fields, messages = {}, []
    current = str(packet.get("currentRelease") or "").strip()
    if (
        packet.get("verdict") != "still_valid"
        or (packet.get("validation") or {}).get("result") != "persists"
        or not current
    ):
        return fields, messages
    if "affectsVersions" not in packet:
        messages.append(
            "Affects Version/s not proposed: this packet has no affects-version snapshot; "
            "re-read the issue fields before editing."
        )
        return fields, messages
    observed = packet.get("affectsVersions") or []
    if not isinstance(observed, list) or any(not isinstance(name, str) for name in observed):
        raise ValueError("affectsVersions must be a list of version names")
    if packet.get("affectsVersionsAmbiguous") is True:
        messages.append(
            "Affects Version/s needs review: the export contains ambiguous version values."
        )
        return fields, messages
    if current in observed:
        return fields, messages
    if "projectVersions" not in row:
        messages.append(
            f"Affects Version/s not proposed: the project versions catalog is needed to confirm {current}."
        )
        return fields, messages
    catalog = json.loads((inputs / required(row, "projectVersions")).read_bytes())
    if not isinstance(catalog, list):
        raise ValueError("projectVersions must contain the Jira project versions array")
    available = {required(item, "name") for item in catalog if item.get("archived") is not True}
    if current not in available:
        messages.append(
            f"Affects Version/s not proposed: {current} is not an available project version; "
            "review the release mapping."
        )
        return fields, messages
    fields["Affects Version/s"] = sorted({*observed, current})
    messages.append(
        f"Proposed Affects Version/s: {current} (confirmed on the release under review)."
    )
    return fields, messages


def routing_plan(packet, row):
    """Preview the proposed Team and Components without writing them."""
    routing = row.get("proposedRouting")
    if routing is None:
        return {}, []
    key = packet.get("key", "fix outcome")
    if not isinstance(routing, dict):
        raise ValueError(f"{key} proposedRouting must be an object")
    team = routing.get("team")
    components = routing.get("components")
    if team is not None and (not isinstance(team, str) or not team.strip()):
        raise ValueError(f"{key} proposedRouting team must be a team name")
    if components is not None and (
        not isinstance(components, list)
        or not components
        or any(not isinstance(name, str) or not name.strip() for name in components)
    ):
        raise ValueError(f"{key} proposedRouting components must be a list of component names")
    if not team and not components:
        raise ValueError(f"{key} proposedRouting needs a team or components")
    fields = {}
    parts = []
    if team:
        fields["Team"] = team
        parts.append(f"Team: {team}")
    if components:
        fields["Components"] = list(components)
        parts.append("components: " + ", ".join(components))
    return fields, ["Proposed " + "; ".join(parts) + "."]


def priority_plan(packet):
    """Suggest a priority only when Jira has none. Triage never revises one.

    Priority is a planning decision, so the reviewed comment carries the
    suggestion and a human applies it. An issue that already has a level keeps
    it: a second opinion would overrule a person's deliberate call.
    """
    observed = as_text(packet.get("priority")).strip()
    suggestion = packet.get("prioritySuggestion") or {}
    if observed.casefold() not in UNSET_PRIORITIES:
        if suggestion:
            raise ValueError(
                f"{packet.get('key')} already has priority {observed}; triage only suggests a "
                "priority when the field is unset"
            )
        return []
    if packet.get("verdict") != "still_valid":
        if suggestion:
            raise ValueError(
                f"{packet.get('key')} has no still-valid finding; a priority needs an "
                "established impact"
            )
        return []
    if not suggestion:
        return [
            "Priority is unset and neither the report nor the discussion establishes one. "
            "The component lead decides the level."
        ]
    level = as_text(suggestion.get("level")).strip()
    reason = as_text(suggestion.get("reason")).strip()
    return [f"Priority is unset. The evidence supports {level}: {reason}"]


def story_points_plan(packet):
    """Estimate story points only when Jira has none. Triage never revises a team's estimate.

    Like priority, the estimate is a suggestion the human reviewer applies. An
    issue that already carries points keeps them: a second opinion would
    overrule the team's deliberate call.
    """
    observed = packet.get("storyPoints")
    suggestion = packet.get("storyPointsSuggestion") or {}
    if observed is not None:
        if suggestion:
            raise ValueError(
                f"{packet.get('key')} already has story points ({_points_label(observed)}); "
                "triage only estimates story points when the field is unset"
            )
        return []
    if not suggestion:
        return [
            "Story points are unset. The investigator should record an estimate, or the "
            "team sizes it in refinement."
        ]
    points = suggestion.get("points")
    reason = as_text(suggestion.get("reason")).strip()
    return [f"Story points are unset. The evidence supports {_points_label(points)}: {reason}"]


def _points_label(value):
    points = float(value)
    return str(int(points)) if points.is_integer() else str(points)


def jira_field_plan(packet, stage, row, proposals, inputs):
    """Build a local field preview from the issue snapshot and verified fix targets."""
    # The routing proposal is stage-independent: an untriaged bug missing its
    # Team or Components gets the proposal recorded whatever its outcome.
    fields, messages = routing_plan(packet, row)
    if stage not in {"patch", "existing_fix"}:
        return fields, messages
    if (
        packet.get("fixVersionsEmpty")
        and not packet.get("fixVersions")
        and "projectVersions" in row
    ):
        catalog = json.loads((inputs / required(row, "projectVersions")).read_bytes())
        if not isinstance(catalog, list):
            raise ValueError("projectVersions must contain the Jira project versions array")
        eligible = {
            required(item, "name")
            for item in catalog
            if item.get("archived") is False and item.get("released") is (stage == "existing_fix")
        }
        if stage == "existing_fix":
            targets = {packet.get("fix", {}).get("release")}
        else:
            by_branch = {}
            for proposal in proposals:
                if proposal.get("upstream"):
                    # An upstream patch does not determine this ticket's RHDH release.
                    continue
                for target in [
                    proposal,
                    *(b for b in proposal["backports"] if b["decision"] == "propose"),
                ]:
                    branch = (proposal["repository"], target["branch"])
                    by_branch.setdefault(branch, set()).add(
                        target.get("releaseTarget", {}).get("version")
                    )
            targets = (
                set().union(*by_branch.values())
                if all(len(v) == 1 for v in by_branch.values())
                else set()
            )
        if targets and targets <= eligible:
            fields["Fix Version/s"] = sorted(targets)
            messages.append("Proposed fix versions: " + ", ".join(sorted(targets)) + ".")
    affects_fields, affects_messages = affects_version_plan(packet, row, inputs)
    fields.update(affects_fields)
    messages.extend(affects_messages)
    note_fields, note_message = release_note_plan(packet, row, inputs)
    fields.update(note_fields)
    messages.append(note_message)
    return fields, messages


def release_note_plan(packet, row, inputs):
    note = row.get("releaseNote")
    if not isinstance(note, dict):
        raise ValueError(
            f"{packet.get('key', 'fix outcome')} needs releaseNote wording or a reason"
        )
    observed = packet.get("releaseNoteFields", {})
    decision = note.get("decision", "draft")
    existing_type = observed.get("Release Note Type")
    if isinstance(existing_type, dict):
        existing_type = existing_type.get("value")
    if decision == "retain":
        if not as_text(observed.get("Release Note Text")).strip():
            raise ValueError("retaining a release note requires existing Jira note text")
        return (
            {},
            f"Existing {existing_type or 'release'} note retained. {required(note, 'reason')}",
        )
    if decision == "internal":
        return {}, f"Release note unnecessary for this internal change. {required(note, 'reason')}"
    if decision != "draft":
        raise ValueError("releaseNote.decision must be draft, retain or internal")

    text = required(note, "text")
    note_type = required(note, "type") if "type" in note else None
    if any(len(value.splitlines()) > 1 for value in [text, note_type or ""]):
        raise ValueError("use one line for the proposed release note")
    draft = {
        "Release Note Text": text,
        "Release Note Type": note_type,
        "Release Note Status": "Proposed",
    }
    metadata = {}
    if row.get("releaseNoteEditMeta"):
        path = inputs / required(row, "releaseNoteEditMeta")
        if path.is_file():
            metadata = json.loads(path.read_bytes())["fields"]
    options = {
        field.get("name"): {opt.get("value") for opt in field.get("allowedValues", [])}
        for field in metadata.values()
        if "set" in field.get("operations", ["set"])
    }
    pending = []
    for name, value in draft.items():
        current = observed.get(name)
        if name != "Release Note Text" and isinstance(current, dict):
            current = current.get("value")
        if (
            name not in observed
            or current not in (None, "", value)
            or name not in options
            or (name != "Release Note Text" and (not value or value not in options[name]))
        ):
            pending.append(name)
    if pending:
        suggestion = f"Suggested type {note_type}. " if note_type else ""
        return (
            {},
            f"Release note draft: {text} {suggestion}Suggested status Proposed. Jira field review pending for {', '.join(pending)}.",
        )
    return draft, f"Release note proposed ({note_type}): {text}"


def command_finish(args):
    run = Path(args.out)
    source = Path(args.input)
    packets = json.loads((run / "01-triage/audit/packets.json").read_bytes())["packets"]
    delivery_path = run / "01-triage/audit/delivery.json"
    delivery = json.loads(delivery_path.read_bytes()) if delivery_path.exists() else {}
    verified_metrics = {
        item["key"]: item.get("remoteName") or item["file"]
        for item in delivery.get("attachments", [])
        if item.get("verified") is True
        and isinstance(item.get("key"), str)
        and is_metrics_receipt_name(item["key"], item.get("file"))
    }
    rows = json.loads(source.read_bytes())
    cases = {}
    proofs = {}
    if not isinstance(rows, list):
        raise ValueError("expected an array of follow-through results")
    findings = {p["key"]: p for p in packets}
    for row in rows:
        key = required(row, "key")
        if key not in findings or key in cases:
            raise ValueError("unexpected or duplicate issue: " + key)
        packet = findings[key]
        docs_issue = is_docs_team(packet.get("team", ""))
        case = {
            field: required(row, field) for field in ("stage", "finding", "verification", "next")
        }
        if "resolution" in row:
            case["resolution"] = required(row, "resolution")
        stage = case["stage"]
        classification = packet.get("investigation", {}).get("classification", {})
        review_type = classification.get("kind") in {"feature", "task", "uncertain"}
        if review_type and stage not in {"blocked", "classification_review"}:
            raise ValueError(f"{key} requires human classification review")
        fix_link = ""
        if stage == "patch":
            if docs_issue:
                # The docs team works in AEM; the fix ships as a suggested-fix
                # file attached to the ticket, never a pull request.
                suggested = row.get("suggestedFix")
                if not isinstance(suggested, str) or not suggested.strip():
                    raise ValueError(
                        f"{key} is on the RHDH Documentation team; the fix is suggested in "
                        "a file attached to the Jira ticket, not a pull request. Supply "
                        "suggestedFix with the path to the Markdown or text file inside "
                        "the review directory instead of a patch receipt."
                    )
                target = (run / suggested).resolve()
                if (
                    Path(suggested).is_absolute()
                    or not target.is_relative_to(run.resolve())
                    or not target.is_file()
                    or target.suffix.lower() not in {".md", ".txt"}
                ):
                    raise ValueError(
                        f"{key} suggestedFix must name a Markdown or text file inside "
                        "the review directory"
                    )
                case["proposedAttachment"] = {
                    "path": target.relative_to(run.resolve()).as_posix(),
                    "fileName": target.name,
                }
            elif not any(
                (path.parent / "change.patch").is_file()
                and json.loads(path.read_bytes()).get("outcome") == "review_patch"
                for path in (run / "02-fixes/events" / key).glob("*/receipt.json")
            ):
                raise ValueError(f"{key} needs a verified patch receipt")
        elif stage == "existing_fix":
            fix = packet.get("fix", {})
            errors = packet["verificationErrors"]
            coverage_hold = (
                packet["verdict"] == "unclear"
                and errors
                and all(
                    "customer-field read coverage is incomplete" in error
                    or error == "customer-linked ticket cannot receive a close proposal"
                    for error in errors
                )
            )
            proof_refs = packet.get("proof", {}).get("releaseContains", {}).get("refs", [])
            direct = {
                (item["type"], item["ref"])
                for item in packet.get("evidence", [])
                if item.get("strength") == "direct"
            }
            fix_link = next((fix[t] for t in ("pr", "commit") if (t, fix.get(t)) in direct), "")
            if not (
                ((packet["verdict"] == "already_fixed" and not errors) or coverage_hold)
                and all(fix.get(k) for k in ("released", "merged", "containedInReviewRelease"))
                and fix_link
                and any(("release_note", ref) in direct for ref in proof_refs)
                and packet.get("validation", {}).get("result") == "resolved"
            ):
                raise ValueError(f"{key} needs verified release inclusion")
        elif stage == "verified_resolution":
            if (
                packet["verdict"] not in {"duplicate", "no_longer_valid"}
                or packet["verificationErrors"]
            ):
                raise ValueError(f"{key} needs a verified duplicate or obsolete finding")
        elif stage == "ready_to_close":
            if (
                packet["action"] not in CLOSE_ACTIONS
                or packet["verificationErrors"]
                or packet["commentPlan"]["status"] != "propose"
            ):
                raise ValueError(f"{key} has a closure or delivery hold")
        elif stage == "classification_review" and review_type:
            case["next"] = "Triage owner: review the issue type before scheduling work."
        elif stage == "blocked":
            case["blocker"] = required(row, "blocker")
        else:
            raise ValueError("unknown follow-through stage: " + stage)
        evidence = (source.parent / required(row, "evidence")).resolve()
        if not evidence.is_relative_to(source.parent.resolve()) or evidence.suffix not in {
            ".md",
            ".txt",
            ".json",
            ".log",
        }:
            raise ValueError("expected a local evidence document beside the results")
        data = evidence.read_bytes()
        if not data.strip():
            raise ValueError("empty verification evidence")
        digest = hashlib.sha256(data).hexdigest()
        path = Path("01-triage/audit/followthrough") / f"{key}-{digest[:12]}{evidence.suffix}"
        case["evidence"] = path.as_posix()
        if "nextActions" in row:
            assignments = row["nextActions"]
            if not isinstance(assignments, list) or not assignments:
                raise ValueError(f"{key} needs at least one owner and action")
            case["nextActions"] = []
            for assignment in assignments:
                action = {field: required(assignment, field) for field in ("owner", "action")}
                if "audience" in assignment:
                    if assignment["audience"] not in ("reader", "reviewer"):
                        raise ValueError(f"{key} nextActions audience must be reader or reviewer")
                    action["audience"] = assignment["audience"]
                if "pr" in assignment:
                    action["pr"] = required(assignment, "pr")
                if "links" in assignment:
                    links = assignment["links"]
                    if not isinstance(links, list):
                        raise ValueError(f"{key} needs a list of action links")
                    action["links"] = []
                    for item in links:
                        label, link_path = required(item, "label"), Path(required(item, "path"))
                        if str(link_path) == "@evidence":
                            action["links"].append({"label": label, "path": case["evidence"]})
                            continue
                        target = (run / link_path).resolve()
                        if (
                            link_path.is_absolute()
                            or not target.is_relative_to(run.resolve())
                            or not target.is_file()
                        ):
                            raise ValueError(
                                f"{key} action link must identify a file in the review directory"
                            )
                        action["links"].append(
                            {"label": label, "path": target.relative_to(run.resolve()).as_posix()}
                        )
                case["nextActions"].append(action)
        if stage == "classification_review":
            case["nextActions"] = [
                {
                    "owner": "Triage owner",
                    "action": "Review the proposed issue type",
                    "links": [{"label": "Evidence", "path": case["evidence"]}],
                }
            ]
        if fix_link:
            case["fixedNextStep"] = f"{ref_link(fix_link)} — {_linked_text(case['next'])}"
        proposal_paths = list((run / "02-fixes/events" / key).glob("*/proposal.json"))
        proposals = [json.loads(path.read_bytes()) for path in proposal_paths]
        fields, messages = jira_field_plan(packet, stage, row, proposals, source.parent)
        messages.extend(priority_plan(packet))
        messages.extend(story_points_plan(packet))
        for proposal_path, proposal in zip(proposal_paths, proposals):
            if not proposal.get("upstream"):
                continue
            patch = (proposal_path.parent / "change.patch").relative_to(run).as_posix()
            messages.append(
                f"Upstream fix belongs in {proposal['repository']}: attach `{patch}` to {key} "
                "and mention the upstream follow-up in the comment instead of opening a pull request."
            )
        if known_issue_without_fix_version(packet):
            messages.append(
                "Release Note Type is Known Issue but no Fix Version/s is set. "
                "A Known Issue commits us to fixing it in a future release, so the reporter is asked to name that release."
            )
        steps = row.get("reproductionSteps", [])
        if not isinstance(steps, list) or not all(
            isinstance(step, str) and step.strip() for step in steps
        ):
            raise ValueError(f"{key} reproductionSteps must be a list of nonempty instructions")
        if steps:
            case["reproductionSteps"] = steps
        label_plans = {}
        cluster_label = "rhdh-bug-needs-cluster"
        verification = ""
        if "clusterVerification" in row:
            verification = required(row, "clusterVerification")
            if stage != "blocked":
                raise ValueError(f"{key} clusterVerification requires a blocked investigation")
        labels = [TRIAGED_LABEL, cluster_label] if verification else [TRIAGED_LABEL]
        applied = row.get("appliedLabels", [])
        if not isinstance(applied, list) or any(label not in labels for label in applied):
            raise ValueError(f"{key} appliedLabels must list only labels planned for this issue")
        added, present, proposed = [], [], []
        for label in labels:
            already_present = label in packet.get("labels", [])
            label_plans[label] = {
                "label": label,
                "operation": "already_present" if already_present else "add_if_absent",
                "applied": label in applied,
            }
            if label in applied:
                added.append(f"`{label}`")
            elif already_present:
                present.append(f"`{label}`")
            else:
                proposed.append(f"`{label}`")
        case["triagedLabelPlan"] = label_plans[TRIAGED_LABEL]
        sentences = []
        for prefix, group in [
            ("I've added", added),
            ("Already on the ticket:", present),
            ("Proposed:", proposed),
        ]:
            if group:
                sentences.append(f"{prefix} {' and '.join(group)}.")
        if verification:
            case["jiraLabelPlan"] = {**label_plans[cluster_label], "verification": verification}
            sentences.extend(
                [verification, f"Remove `{cluster_label}` once you record the result."]
            )
        messages.append(" ".join(sentences))
        if review_type:
            messages.append(
                f"Human classification review requested ({classification['kind']}): {classification['basis']}"
            )
        case["proposedJiraFields"] = fields
        case["jiraFieldSummary"] = messages
        named_customer = row.get("customerNamePresent", False)
        if not isinstance(named_customer, bool):
            raise ValueError(f"{key} customerNamePresent must be a boolean")
        requests = []
        if named_customer:
            requests.append(
                "Please remove the customer name from this bug and use a neutral description such as “the affected deployment”."
            )
        if "reporterReproRequest" in row:
            requests.append(required(row, "reporterReproRequest"))
        if known_issue_without_fix_version(packet):
            requests.append(
                "This bug is marked as a Known Issue in its release note but has no Fix Version/s. "
                "A Known Issue commits us to a fix in a future release, so please add the fix version "
                "for the release that will carry the fix."
            )
        reporter = packet.get("reporter") or {}
        name = reporter.get("displayName")
        account = reporter.get("accountId")
        recipient = "Reporter"
        if account and name:
            recipient = "@" + _linked_text(name)
        if requests:
            case["reporterNextStep"] = f"- **{recipient}** — " + " ".join(requests)
            if account and name:
                case["reporterMention"] = {
                    "type": "mention",
                    "attrs": {"id": account, "text": "@" + name},
                }
        original = packet.get("proposedComment")
        if original:
            outcome_field = "resolution" if "resolution" in case else "finding"
            for field in (outcome_field, "verification", "next"):
                value = case[field]
                if "://" in value:
                    raise ValueError(f"{key} needs plain prose in {field}; cite URLs in evidence")
            refs = {item["ref"] for item in packet["evidence"]}
            ref = next(
                (value for value in packet.get("validation", {}).get("refs", []) if value in refs),
                key,
            )
            if "citationRef" in row:
                ref = required(row, "citationRef")
                if ref not in refs:
                    raise ValueError(
                        f"{key} citationRef must reference evidence in the triage packet"
                    )
            citation = "Fix: " + ref_link(fix_link) if fix_link else "Evidence: " + ref_link(ref)
            if not fix_link and any(
                item["ref"] == ref and item["type"] == "doc" for item in packet["evidence"]
            ):
                citation = "Related guidance: " + ref_link(ref)
            if packet.get("verdict") == "duplicate":
                citation = "Canonical issue: " + ref_link(packet["target"])
            public_prs = row.get("reviewPRs", [])
            verified_prs = {
                item["ref"]
                for item in packet["evidence"]
                if item["type"] == "pr" and item.get("strength") == "direct"
            }
            if not isinstance(public_prs, list) or not all(
                isinstance(url, str)
                and url in verified_prs
                and re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/pull/[1-9]\d*", url)
                for url in public_prs
            ):
                raise ValueError(f"{key} reviewPRs must be directly evidenced GitHub pull requests")
            if any(upstream_pull_request(url) for url in public_prs):
                raise ValueError(
                    f"{key} upstream fixes are attached to the ticket as a patch, not proposed as pull requests"
                )
            bullets = []
            pending_prs = dict.fromkeys(public_prs)
            for assignment in case.get("nextActions", []):
                if assignment.get("audience") == "reviewer":
                    # A reviewer-audience action instructs the person who
                    # approves this draft — it is review material and
                    # never a Jira reader's next step. The case keeps it.
                    continue
                text = _linked_text(assignment["action"]).rstrip(".")
                owner = _linked_text(assignment["owner"])
                pr = assignment.get("pr")
                if pr:
                    if pr not in public_prs:
                        raise ValueError(f"{key} action PR must be a verified reviewPR")
                    if upstream_pull_request(pr):
                        raise ValueError(
                            f"{key} attach the upstream patch to the ticket instead of opening a pull request"
                        )
                    pending_prs.pop(pr, None)
                    target = ref_link(pr)
                else:
                    links = [
                        item
                        for item in assignment.get("links", [])
                        if item["path"] != f"01-triage/comments/{key}.md"
                    ]
                    target = ""
                    if links:
                        item = links[0]
                        target = f"[{_linked_text(item['label'])}](../../{quote(item['path'])})"
                bullets.append(f"- **{owner}** — {text}" + (f": {target}" if target else "."))
            if not bullets:
                bullets.append("- " + _linked_text(case["next"]))
            bullets.extend(f"- Review pull request: {ref_link(url)}" for url in pending_prs)
            if packet.get("verdict") == "duplicate":
                bullets.append("- " + citation)
            tldr = _linked_text(case[outcome_field]) + " " + release_summary(packet, stage, run)
            if "Fix Version/s" in fields:
                tldr = tldr.replace("Exact fix version unconfirmed.", "").strip()
            if messages:
                tldr += "\n\n" + "\n\n".join(_linked_text(message) for message in messages)
            if "featureRequest" in row and not review_type:
                capability = required(row, "featureRequest")
                if account and name:
                    case["featureRequesterMention"] = {
                        "type": "mention",
                        "attrs": {"id": account, "text": "@" + name},
                    }
                tldr += f" {recipient}, please open a feature request for {_linked_text(capability)} if you still need it."
            next_steps = (
                case.get("fixedNextStep") or "\n".join(bullets) or _linked_text(case["next"])
            )
            if requests:
                next_steps = case["reporterNextStep"] + "\n" + next_steps
            heading = f"**Re: {ref_link(key)}**"
            if not named_customer:
                heading += " · " + _linked_text(packet["summary"])
            case["proposedComment"] = "\n\n".join(
                (
                    heading,
                    "### TL;DR",
                    tldr,
                    *(
                        [
                            "### How to reproduce",
                            "\n".join(
                                f"{i}. {_linked_text(step)}" for i, step in enumerate(steps, 1)
                            ),
                        ]
                        if steps
                        else []
                    ),
                    "### Next steps",
                    next_steps,
                    comment_footer(
                        packet["commentPlan"]["reference"],
                        # The footer may claim an attached receipt only
                        # when a verified upload is recorded, so the
                        # pointer names what a Jira reader can open.
                        verified_metrics.get(key, "")
                        if packet["commentPlan"].get("metricsFile")
                        else "",
                    ),
                )
            )
            case["delivery"] = (
                "suppress" if packet["commentPlan"]["status"] == "suppress" else "review_required"
            )
            # Private by default: triage comments contain AI-generated analysis,
            # internal tool references and reporter identity. Restrict to
            # Red Hat Employee so the host does not need to remember it.
            case["commentVisibility"] = dict(DEFAULT_COMMENT_VISIBILITY)
            # Keep the plan's visibility in sync for auditability.
            if packet.get("commentPlan", {}).get("commentVisibility"):
                case["commentVisibility"] = dict(packet["commentPlan"]["commentVisibility"])
        observed = packet.get("status") or "Unknown"
        transition = {"observed": observed, "applied": False}
        if docs_issue:
            transition["state"] = "no_action"
            transition["reason"] = (
                "on the RHDH Documentation team; status stays untouched and the fix ships as an attached file"
            )
        elif observed.casefold() == "review":
            transition["state"] = "already_review"
        elif (
            case.get("proposedComment")
            and case["delivery"] != "suppress"
            and stage not in {"blocked", "classification_review"}
            and observed != "Unknown"
        ):
            transition.update(state="proposed_after_comment", target="Review")
        else:
            transition["state"] = "no_action"
        case["jiraTransition"] = transition
        verdict = packet.get("verdict")
        inconclusive = verdict == "unclear" and (
            packet.get("verificationErrors")
            or packet.get("gaps")
            or packet.get("investigationOutcome") == "not_determined"
        )
        review_prs = list(public_prs) if original else []
        if original and row.get("citationRef") in verified_prs and ref not in review_prs:
            review_prs.append(ref)
        pending_fix_check = verdict in {"still_valid", "needs_repro", "unclear"} and review_prs
        if stage == "blocked" and (inconclusive or pending_fix_check):
            fingerprint = packet.get("commentPlan", {}).get("reference", "")
            all_gaps = list(
                dict.fromkeys(packet.get("verificationErrors", []) + packet.get("gaps", []))
            )
            # Analyst-supplied next step takes precedence over the generic
            # packet recommendation — same resolution in structured output
            # and rendered Markdown so the two never disagree.
            resolved_next = case.get("next", "") or packet.get("recommendedStep", "")
            plan = packet["commentPlan"]
            preview_md = "\n\n".join(
                (
                    f"**Re: {ref_link(key)}**",
                    "### TL;DR",
                    f"Triage verdict: {verdict.replace('_', ' ')}. "
                    + _linked_text(case["finding"]),
                    _linked_text(case["verification"]),
                    _linked_text(case["blocker"]),
                    *([] if review_prs else ["Evidence: " + ref_link(ref if original else key)]),
                    "### Next steps",
                    "- "
                    + _linked_text(resolved_next)
                    + (" — " + ", ".join(ref_link(pr) for pr in review_prs) if review_prs else ""),
                    comment_footer(
                        fingerprint,
                        verified_metrics.get(key, "") if plan.get("metricsFile") else "",
                    ),
                )
            )
            case["reviewPreview"] = {
                "verdict": verdict,
                "gaps": all_gaps,
                "nextStep": resolved_next,
                "fingerprint": fingerprint,
                "markdown": preview_md,
                "adf": render_adf(preview_md),
            }
            eligible = original and plan["status"] in {"propose", "review_required"}
            case["delivery"] = "comment_only" if eligible else "review_only"
            if eligible:
                case["proposedComment"] = preview_md
            else:
                case.pop("proposedComment", None)
            case["jiraTransition"] = {
                "observed": transition["observed"],
                "state": "no_action",
                "applied": False,
                "reason": "The remaining check is handed to the reviewer.",
            }
            for field in (
                "triagedLabelPlan",
                "jiraLabelPlan",
                "proposedJiraFields",
                "jiraFieldSummary",
                "reporterNextStep",
                "reporterMention",
                "featureRequesterMention",
                "reproductionSteps",
                "proposedAttachment",
            ):
                case.pop(field, None)
        proofs[path] = data
        cases[key] = case
    if cases.keys() != findings.keys():
        raise ValueError("expected one evidenced outcome for every selected bug")
    summary_path = run / "run.json"
    summary = json.loads(summary_path.read_bytes())
    summary["cases"] = cases
    for path, data in proofs.items():
        target = run / path
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, data)
    atomic_write(summary_path, (json.dumps(summary, indent=2) + "\n").encode())
    # --- after-validation write boundary ---
    # Deliverable comment files and review-only artifacts are written here
    # so that a validation failure in a later case never partially mutates
    # the output of a successfully validated earlier case.
    for key, case in cases.items():
        if case.get("delivery") == "review_only" and "reviewPreview" in case:
            preview = case["reviewPreview"]
            review_only_dir = run / "01-triage/review-only"
            review_only_dir.mkdir(parents=True, exist_ok=True)
            atomic_write(
                review_only_dir / f"{key}.md",
                (preview["markdown"] + "\n").encode(),
            )
            atomic_write(
                review_only_dir / f"{key}.adf.json",
                (json.dumps(preview["adf"], indent=2, ensure_ascii=False) + "\n").encode(),
            )
            # Clean stale deliverable comment files from the run phase
            for suffix in (f"{key}.md", f"{key}.adf.json"):
                stale = run / "01-triage/comments" / suffix
                if stale.is_file():
                    stale.unlink()
        elif case.get("proposedComment"):
            for suffix in ("md", "adf.json"):
                (run / "01-triage/review-only" / f"{key}.{suffix}").unlink(missing_ok=True)
            atomic_write(
                run / "01-triage/comments" / f"{key}.md", (case["proposedComment"] + "\n").encode()
            )
            atomic_write(
                run / "01-triage/comments" / f"{key}.adf.json",
                (
                    json.dumps(render_adf(case["proposedComment"]), indent=2, ensure_ascii=False)
                    + "\n"
                ).encode(),
            )
    refresh_review(run)
    index = render_cycle_index(run)
    if index is not None:
        atomic_write(run.parent / "START-HERE.md", index.encode())
    metrics_planned = {
        item.get("key"): (item.get("commentPlan") or {}).get("metricsFile", "")
        for item in packets
        if isinstance(item, dict)
    }
    unverified = [
        key
        for key, case in cases.items()
        if case.get("proposedComment") and metrics_planned.get(key) and key not in verified_metrics
    ]
    if unverified:
        print(
            "metrics receipt not recorded as attached for "
            + ", ".join(sorted(unverified))
            + "; those footers omit the Triage metrics line. Record a host upload with: "
            "triage.py metrics --run RUN --record-attachment KEY=<jira attachment name>"
        )
    return 0
