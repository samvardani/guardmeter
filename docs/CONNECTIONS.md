# Read staging evidence directly

GuardMeter 0.16 reads existing Shopify order timelines, HubSpot deal stages and n8n executions over HTTPS. It never creates test orders, updates a deal or launches a workflow. This release was tested against simulated provider responses. Verify the expected history against a disposable staging record before relying on the result.

## Prepare a trial

1. Create a separate staging fixture per case, version and repeat. For Shopify and HubSpot capture a known initial state before recording the start time. For n8n record the time before triggering the workflow.
2. Exercise each version independently. Wait for retries to settle. Note the numeric provider record ID as a string. Use a fresh fixture on rerun.
3. Create the policy in **Workflows** or write JSON. Set the source to `shopify`, `crm` for HubSpot, or `n8n`. Use short aliases for events and states. Choose at least one critical case.
4. Store a private connection plan outside the repository. Each trial references one record. Use the actual start times with UTC offsets. The example IDs and dates are placeholders.
5. Set only the appropriate environment variables in a trusted local shell or secret manager. Do not put credentials in the policy, plan or browser. Use least-privilege staging tokens.

Example HubSpot policy in `policy.json`

```json
{"source":"crm","baseline":"current","candidate":"proposed","repeats":1,"reviewer":"qa",
 "rules":[{"case":"qualify","initial":"new","events":["qualified"],"final":"qualified","critical":true}]}
```

Example private `plan.json`

```json
{"provider":"hubspot","aliases":{"appointmentscheduled":"new","qualifiedtobuy":"qualified"},
 "trials":[
  {"case":"qualify","version":"current","repeat":1,"record":"100","started_at":"2026-12-23T09:00:00Z"},
  {"case":"qualify","version":"proposed","repeat":1,"record":"101","started_at":"2026-12-23T09:10:00Z"}
 ]}
```

Use the real stage values from your pipeline. The aliases map exact provider values to policy labels. Events are checked in order and repeated events count. Do not merge distinct outcomes under one alias. Unmapped labels must be safe short identifiers. Use nonsensitive staging names because reports include labels.

## Configure a provider

| Plan provider | Operator environment | Observations |
|---|---|---|
| shopify | GUARDMETER_SHOPIFY_STORE (shop slug only), GUARDMETER_SHOPIFY_TOKEN (read_orders) | [Admin GraphQL Order](https://shopify.dev/docs/api/admin-graphql/2026-10/objects/Order) and [Event](https://shopify.dev/docs/api/admin-graphql/2026-10/interfaces/Event). Use numeric order ID without the GID prefix. The connector reads action values since trial start and derives open or cancelled from cancelledAt. Here open means uncancelled, independent of fulfillment status. |
| hubspot | GUARDMETER_HUBSPOT_TOKEN (crm.objects.deals.read) | [Deals API](https://developers.hubspot.com/docs/api-reference/legacy/crm/objects/deals/guide). Reads dealstage history, the preceding stage and the current stage. The connector cannot infer writes that HubSpot does not retain. |
| n8n | GUARDMETER_N8N_ORIGIN (HTTPS origin, no path), GUARDMETER_N8N_API_KEY (execution read) | [Public API](https://docs.n8n.io/api/authentication/). Reads one completed execution with saved data. Use ready for the initial state, execution-indexed node names for events and the execution status for the final state. Node execution does not prove an external transaction committed. |

## Check both versions

```sh
guardmeter workflow --policy policy.json --connect plan.json --out decision.html > result.json
```

Exit 0 approves, 1 blocks and 2 means incomplete evidence or invalid configuration. A filtered check using `--case` cannot approve. Use a fresh output path and check exit status before consuming any report.

For the local app, set `GUARDMETER_CONNECTION_PLAN` to the absolute plan path before running `guardmeter serve --open`. Open Workflows, load the policy and choose **Check connected records**. Use a trusted local computer on loopback only. The server reads the configured plan and never accepts a provider URL, file path or key from the browser. Unset the plan and credentials when finished.

Limits include 500 trials per plan, 20 pages per order, 8 MB per provider response and a default 24-hour window. A provider record older than the trial, missing history, conflicting ordering, invalid field, or failed API read withholds approval. A no-op with no fresh provider timestamp needs independent staging evidence. The operator must confirm trial-to-record assignments, event coverage, settling time and whether the provider logs the effects under test. Use [sanitized exports](WORKFLOWS.md) for other shapes.
