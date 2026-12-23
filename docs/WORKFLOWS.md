# Check a support workflow

Use Python 3.11+ and the current source checkout. Install with `python -m pip install .` then run `guardmeter serve --open`. Open **Workflows** at http://127.0.0.1:8765/workflows. The demo and local checker never call a model or merchant API.

## From a conversation to an agreed rule

Start with sanitized, labeled conversations. Import CSV or JSONL in **Start from labeled support conversations**. Remove free text, identifiers and credentials first. The importer extracts these four columns, discards unrelated columns and replaces the current draft. An operator must supply expected results independently.

```csv
case,initial,expected_events,expected_final
timeout,open,verify|cancel|reconcile,cancelled
shipped,shipped,verify|handoff,shipped
no-consent,open,,open
```

Choose short aliases for the reviewer, cases, versions and event names. Edit the steps, critical flags, brand and repeat count, then save policy JSON. Empty expected events means no activity. Use distinct version labels, at least one critical case and 1–20 repeats. Keep the same policy for both versions. Save before leaving the page. Data stays in memory until downloaded or discarded.

Use [direct connections](CONNECTIONS.md) for Shopify orders, HubSpot deals or n8n executions, or continue with file imports below.

## Supply independent observations

Start every trial from a fresh staging fixture. Record only effects for the correct account and order, sorted by time. Encode wrong-object writes as distinct events. Do not infer success from the agent's answer. Wait for asynchronous retries to settle, then export one row per attempt per case per version, including attempts with zero events. Supply a unique pseudonymous correlation label, a timezone-aware observation timestamp and the complete matching event history. Use JSON arrays for events or pipe separators in CSV.

```json
{"case":"timeout","version":"current","repeat":1,"correlation":"trial-01","source":"staging","observed_at":"2026-12-23T00:00:00Z","initial":"open","events":["verify","cancel","reconcile"],"final":"cancelled"}
```

The example date is illustrative. Export fresh observations. The default window is 24 hours, configurable through max_age_hours (1–720). Unknown, duplicate, missing, stale or future observations prevent approval. A critical candidate mismatch blocks even if other evidence is incomplete. Noncritical failures are advisory. Baseline failures remain visible. A diagnostic subset never approves. The report includes event labels, cases, states, versions, reviewer and brand. Inspect before sharing. Source and reviewer are operator declarations. The checker does not authenticate a source, infer missing events, evaluate arbitrary transcript text, or run an order.

### Export integrations

- **Shopify** · use a development store and a sanitized middleware export. Join order history to trial metadata locally. Map order state and the event list. A list of orders showing only the final status cannot reveal duplicate operations.
- **CRM** · export deduplicated case aliases, pipeline changes and handoffs. Preserve repeated write events. A mapping file such as `{"case":"test_case","events":"activity_names","final":"stage"}` maps canonical keys to export headers. Unmapped fields use canonical names.
- **n8n** · supply a JSON array of items containing a json object per trial or a flat JSONL export. Aggregate intermediate steps before export. Choose the matching source label in the editor and every record.
- **Generic staging** · use the staging source. **fixture** is reserved for synthetic data and always labeled in the report.

Use the local server with sanitized inputs. The browser sends the selected file to the GuardMeter server when comparing (or importing labeled cases). Do not expose the server publicly. The UI limits file size to 1.4 MB. Use the CLI for larger files.

## Release checks and recurring monitoring

```sh
guardmeter workflow --policy policy.json --records observations.jsonl --out decision.html > decision.json
```

Add `--mapping columns.json` for custom columns. Use `--case timeout` only for diagnosis. Exit codes are 0 for approval, 1 for a block and 2 for inconclusive or invalid input. Treat any nonzero result as a stop. Use a fresh output directory per check. Run the command after each staging export or schedule [the monitoring script](../scripts/check-workflow.sh) in your own environment. The script archives decisions and compares the latest completed verdict. It does not collect observations. A stale export requires a new staging run. Use private CI storage with retention limits. Never post raw records to PRs.

For endpoint checks the [starter](../guardmeter/data/starter/README.md) uses a separate suite and policy. A reviewed scenario decision requires a current full suite identity, recorded repeats, reviewer labels and a deterministic assertion that fails against the built-in no-op target on every case. Keep input files together when following replay instructions. Re-run legacy artifacts before requesting reviewed approval. The default endpoint gate does not prove downstream side effects.
