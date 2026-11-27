# GitBook API reference sync example

Publishes a registry of records as GitBook pages, one page per record, and keeps them in sync through change requests. The example registry is `errors.yaml`, the error codes of a fictional messaging API.

This is the companion code for two GitBook guides:

* [Generate reference pages from structured data with the GitBook API](https://gitbook.com/docs/guides/docs-workflow-optimization/generate-reference-pages-from-structured-data)
* [Run a GitBook API sync from CI](https://gitbook.com/docs/guides/docs-workflow-optimization/run-a-gitbook-api-sync-from-ci)

## Run it

```bash
pip install -r requirements.txt
export GITBOOK_API_TOKEN="your_api_token_here"   # personal access token, Read & write
export GITBOOK_SPACE_ID="your_space_id"
python sync.py --dry-run
python sync.py
```

The space needs a page at `errors/error-reference`. Change `PARENT_PATH` in `sync.py` to use another page.

## Files

| File | What it is |
| ---- | ---------- |
| `sync.py` | The sync script. Standard library plus PyYAML. |
| `errors.yaml` | Example registry: 62 error codes in 9 categories. |
| `.github/workflows/sync-error-reference.yml` | Runs the sync when `errors.yaml` changes on `main`. |
