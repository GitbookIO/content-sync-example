#!/usr/bin/env python3
"""Publish an error code registry (errors.yaml) as GitBook pages.

Each record becomes one page under a parent page. The script reads the
registry and the pages already in GitBook, works out what is new, changed or
removed, and applies the difference in a change request.

    export GITBOOK_API_TOKEN=...   # personal access token
    export GITBOOK_SPACE_ID=...
    python sync.py --dry-run       # show the plan, write nothing
    python sync.py                 # write the changes to a change request
    python sync.py --merge         # ... and merge it

Changes go into the script's own open change request if there is one, so
repeated runs update it instead of opening another. Use --new to force a new one.

Requires PyYAML (pip install pyyaml). Everything else is the standard library.
"""
import argparse
import bisect
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request

import yaml

API_URL = "https://api.gitbook.com/v1"
PARENT_PATH = "errors/error-reference"  # page the error pages live under
BATCH_SIZE = 50                         # max changes per request (API limit)
SUBJECT = "Sync error reference"        # change request subject, used to find it again
CATEGORY_TAG = "error-category"         # tag category that groups the tags
TEMPLATE_VERSION = "1"                  # bump to re-render every page


# --- API client ---------------------------------------------------------------

class APIError(Exception):
    def __init__(self, status, message):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


def api(method, path, body=None):
    """Call the GitBook API and return the parsed JSON response."""
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(5):
        req = urllib.request.Request(API_URL + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {os.environ['GITBOOK_API_TOKEN']}")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as resp:
                raw = resp.read().decode()
                result = json.loads(raw) if raw else None
                log_request(method, path, body, resp.status, result)
                return result
        except urllib.error.HTTPError as err:
            raw = err.read().decode()
            try:
                message = json.loads(raw)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = raw
            log_request(method, path, body, err.code, message)
            if err.code == 429 and attempt < 4:  # rate limited: wait and retry
                time.sleep(int(err.headers.get("Retry-After") or 2 ** attempt))
                continue
            raise APIError(err.code, message) from None


def log_request(method, path, body, status, response):
    """Append requests to the file named in SYNC_LOG (never the token)."""
    if os.environ.get("SYNC_LOG"):
        with open(os.environ["SYNC_LOG"], "a") as f:
            f.write(json.dumps({"method": method, "path": path, "body": body,
                                "status": status, "response": response}) + "\n")


# --- Registry -----------------------------------------------------------------

def load_registry(path):
    with open(path) as f:
        data = yaml.safe_load(f)
    records = {r["code"]: r for r in data["errors"]}
    return records, data["categories"]


def page_slug(code):
    return code.replace("_", "-")


def stable_key(code):
    return f"error-{code}"


def tag_slug(category):
    return "error-" + category.replace("_", "-")


def fingerprint(record, records):
    """Hash of everything that goes into a page.

    Includes the related codes that exist and their titles, so a page is
    re-rendered when a code it links to is removed, added back or renamed.
    """
    linked = {c: records[c]["title"] for c in record.get("related", []) if c in records}
    payload = {"template": TEMPLATE_VERSION, "record": record, "linked": linked}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def render(record, records, categories, link_for):
    """Return the page Markdown, and whether any link could not be resolved yet.

    link_for(code) returns a link target, or None if the page does not exist yet.
    """
    code = record["code"]
    pending = False
    related = []
    for other in record.get("related", []):
        if other not in records:
            related.append(f"* `{other}` (no longer returned by the API)")
            continue
        target = link_for(other)
        if target is None:
            pending = True  # page is created in a later batch: link it afterwards
            related.append(f"* `{other}` — {records[other]['title']}")
        else:
            related.append(f"* [`{other}`]({target}) — {records[other]['title']}")

    example = {"error": {"code": code, "message": record["title"] + ".",
                         "request_id": "req_7Hq2LmA"}}
    md = "\n".join([
        "---",
        f"description: {json.dumps(record['title'])}",
        "tags:",
        f"  - {tag_slug(record['category'])}",
        "---",
        "",
        f"# {code}",
        "",
        "| HTTP status | Category |",
        "| ----------- | -------- |",
        f"| `{record['status']}` | {categories[record['category']]} |",
        "",
        "## What it means",
        "",
        record["description"],
        "",
        "## How to fix it",
        "",
        record["resolution"],
        "",
        "## Example response",
        "",
        "```json",
        json.dumps(example, indent=2),
        "```",
        "",
    ])
    if related:
        md += "\n## Related errors\n\n" + "\n".join(related) + "\n"
    return md, pending


# --- Reading GitBook ----------------------------------------------------------

def content_path(space, change_request=None):
    if change_request:
        return f"/spaces/{space}/change-requests/{change_request}/content"
    return f"/spaces/{space}/content"


def find_page(pages, path):
    for page in pages:
        if page.get("path") == path:
            return page
        found = find_page(page.get("pages", []), path)
        if found:
            return found
    return None


def all_pages(pages):
    for page in pages:
        yield page
        yield from all_pages(page.get("pages", []))


def read_state(space, change_request=None):
    """Return the parent page, the pages this script manages, and known tags."""
    pages = api("GET", content_path(space, change_request) + "/pages")["pages"]
    parent = find_page(pages, PARENT_PATH)
    if parent is None:
        sys.exit(f"Parent page '{PARENT_PATH}' not found in the space.")

    # Pages the script created carry the error code in a page variable.
    managed = {}
    for page in parent.get("pages", []):
        code = (page.get("variables") or {}).get("error_code")
        if code:
            managed[code] = page
        else:
            print(f"  note: leaving '{page['title']}' alone (not created by this script)")

    # Tags: the published tag list, plus tags already used by pages in this
    # change request (there is no endpoint for a change request's tags).
    tags = {t["slug"] for t in api("GET", f"/spaces/{space}/content/tags")["tags"]}
    for page in all_pages(pages):
        tags.update(t["tag"]["tag"] for t in page.get("tags") or [])
    # A category cannot be put on a page, so it never shows up above. If one
    # of its tags is in use, the category exists.
    if any(t.startswith("error-") and t != CATEGORY_TAG for t in tags):
        tags.add(CATEGORY_TAG)
    return parent, managed, tags


def find_sync_change_request(space):
    """Return this script's newest unmerged change request, or None.

    Reusing it means repeated CI runs update one change request instead of
    opening a new one each time.
    """
    me = api("GET", "/user")["id"]
    found = []
    for status in ("draft", "open"):  # the list only returns one status at a time
        result = api("GET", f"/spaces/{space}/change-requests?status={status}&creator={me}&limit=100")
        found += [cr for cr in result["items"] if cr["subject"] == SUBJECT]
    return max(found, key=lambda cr: cr["updatedAt"], default=None)


# --- Planning -----------------------------------------------------------------

def make_plan(records, managed):
    plan = {"insert": [], "update": [], "unchanged": [], "delete": []}
    for code, record in sorted(records.items()):
        page = managed.get(code)
        if page is None:
            plan["insert"].append(code)
        elif (page.get("variables") or {}).get("sync_hash") != fingerprint(record, records):
            plan["update"].append(code)
        else:
            plan["unchanged"].append(code)
    plan["delete"] = sorted(code for code in managed if code not in records)
    return plan


def print_plan(plan):
    for action in ("insert", "update", "delete"):
        for code in plan[action]:
            print(f"  {action:7} {code}")
    print(f"  {len(plan['insert'])} new, {len(plan['update'])} changed, "
          f"{len(plan['delete'])} removed, {len(plan['unchanged'])} unchanged")


# --- Writing ------------------------------------------------------------------

def tag_changes(records, categories, known_tags):
    """Create the category and any category tags that do not exist yet."""
    new = []
    if CATEGORY_TAG not in known_tags:
        new.append({"label": "Error category", "slug": CATEGORY_TAG, "kind": "category"})
    for category in sorted({r["category"] for r in records.values()}):
        if tag_slug(category) not in known_tags:
            new.append({"label": categories[category], "slug": tag_slug(category),
                        "parent": CATEGORY_TAG})
    return [{"operation": "insert_tags", "tags": new}] if new else []


def page_fields(record, records, markdown):
    code = record["code"]
    return {
        "title": code,
        "slug": page_slug(code),  # always explicit: a title change must not move the page
        "variables": {"error_code": code, "sync_hash": fingerprint(record, records)},
        "document": {"markdown": markdown},
    }


def apply_plan(space, change_request, revision, plan, records, categories,
               parent_id, managed, known_tags):
    """Write the plan in batches. Returns a summary dict."""
    ids = {code: page["id"] for code, page in managed.items() if code in records}
    work = tag_changes(records, categories, known_tags)
    work += [("delete", code) for code in plan["delete"]]
    work += [("update", code) for code in plan["update"]]
    work += [("insert", code) for code in plan["insert"]]
    batches = [work[i:i + BATCH_SIZE] for i in range(0, len(work), BATCH_SIZE)]

    # Codes under the parent, in order, so each new page is inserted at its
    # sorted position instead of at the end.
    siblings = sorted(code for code in managed if code in records)
    needs_relink = []
    for number, batch in enumerate(batches, start=1):
        # Pages inserted in this batch can be linked to with ./<ref>.md
        batch_refs = {item[1] for item in batch if isinstance(item, tuple) and item[0] == "insert"}

        def link_for(code):
            if code in ids:
                return f"/pages/{ids[code]}"
            if code in batch_refs:
                return f"./{code}.md"
            return None

        changes = []
        for item in batch:
            if isinstance(item, dict):  # tag change
                changes.append(item)
                continue
            action, code = item
            if action == "delete":
                changes.append({"operation": "delete_page", "page": managed[code]["id"]})
                continue
            markdown, pending = render(records[code], records, categories, link_for)
            if pending:
                needs_relink.append(code)
            fields = page_fields(records[code], records, markdown)
            if action == "update":
                changes.append({"operation": "update_page", "page": ids[code], **fields})
            else:
                position = bisect.bisect_left(siblings, code)
                siblings.insert(position, code)
                changes.append({"operation": "insert_page", "ref": code,
                                "stableKey": stable_key(code), "into": parent_id,
                                "at": position, **fields})

        revision = write_batch(space, change_request, revision, changes, number, len(batches), ids)

    # Second pass: pages that linked to pages created in a later batch.
    relinked = 0
    for start in range(0, len(needs_relink), BATCH_SIZE):
        chunk = needs_relink[start:start + BATCH_SIZE]
        changes = []
        for code in chunk:
            markdown, _ = render(records[code], records, categories,
                                 lambda c: f"/pages/{ids[c]}" if c in ids else None)
            changes.append({"operation": "update_page", "page": ids[code],
                            "document": {"markdown": markdown}})
        revision = write_batch(space, change_request, revision, changes, "relink", None, ids)
        relinked += len(chunk)
    return {"batches": len(batches), "relinked": relinked,
            "tags_created": sum(len(c["tags"]) for c in tag_changes(records, categories, known_tags))}


def write_batch(space, change_request, revision, changes, number, total, ids):
    """Send one batch, guarded by expectedRevision. Returns the new revision."""
    label = f"batch {number}/{total}" if total else f"batch {number}"
    try:
        result = api("POST", f"/spaces/{space}/change-requests/{change_request}/content?compat=false",
                     {"changes": changes, "expectedRevision": revision})
    except APIError as err:
        if err.status == 409:
            sys.exit(f"{label}: the change request changed since it was read. Nothing in this "
                     f"batch was applied. Run the sync again to re-read it.\n  {err}")
        sys.exit(f"{label}: rejected, nothing in this batch was applied. Earlier batches stay "
                 f"in the change request; run the sync again with --change-request "
                 f"{change_request} after fixing the cause.\n  {err}")
    for change in result["changes"]:
        if change["object"] == "created_page":
            ids[change["ref"]] = change["page"]["id"]  # ref is the error code
    print(f"  {label}: {len(changes)} changes applied")
    return result["changeRequest"]["revision"]


# --- Main ---------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--registry", default="errors.yaml")
    parser.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    parser.add_argument("--merge", action="store_true", help="merge the change request")
    parser.add_argument("--change-request", help="use this change request (ID or number)")
    parser.add_argument("--new", action="store_true",
                        help="open a new change request even if an earlier one is still open")
    args = parser.parse_args()

    space = os.environ["GITBOOK_SPACE_ID"]
    records, categories = load_registry(args.registry)

    # Work in the given change request, else this script's open one, else
    # plan against the live content and open a change request only if needed.
    if args.change_request:
        change_request = api("GET", f"/spaces/{space}/change-requests/{args.change_request}")
    elif not args.new:
        change_request = find_sync_change_request(space)
    else:
        change_request = None
    if change_request:
        print(f"Reading change request #{change_request['number']}")
    else:
        print("Reading live content")
    parent, managed, tags = read_state(space, change_request and change_request["id"])
    plan = make_plan(records, managed)
    print_plan(plan)
    if args.dry_run:
        return
    has_changes = plan["insert"] or plan["update"] or plan["delete"]
    if not has_changes and not (change_request and args.merge):
        print("Nothing to change.")
        return

    if change_request is None:
        change_request = api("POST", f"/spaces/{space}/change-requests", {"subject": SUBJECT})
        # Re-read from the new change request so the plan matches what it contains.
        parent, managed, tags = read_state(space, change_request["id"])
        plan = make_plan(records, managed)

    if has_changes:
        summary = apply_plan(space, change_request["id"], change_request["revision"], plan,
                             records, categories, parent["id"], managed, tags)
        print(f"Created {len(plan['insert'])}, updated {len(plan['update'])}, "
              f"deleted {len(plan['delete'])}, unchanged {len(plan['unchanged'])} "
              f"({summary['batches']} batches, {summary['relinked']} pages relinked, "
              f"{summary['tags_created']} tags created)")
    print(f"Change request: {change_request['urls']['app']}")

    if args.merge:
        result = api("POST", f"/spaces/{space}/change-requests/{change_request['id']}/merge")
        print(f"Merged: {result['result']}")


if __name__ == "__main__":
    main()
