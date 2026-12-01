# AI Issue Triage Agent — Project Status

Updated 1 December 2026 · [Original architecture and build plan](AI_Issue_Triage_Agent_Plan.md)

## Project goal

Build a GitHub assistant that helps maintainers handle new issues. It should find similar older reports, explain whether the issue looks like a duplicate, suggest a label and priority, and draft a reply. A maintainer can edit or approve the suggestions before the app posts anything to GitHub. A public demo should let visitors try the workflow by pasting a report without signing in. The plan targets zero ongoing hosting and API costs.

## Where we are now

The **local duplicate-checking demo is complete**. The **full GitHub triage application is in progress**. The current demo takes a pasted report, shows five similar VS Code issues, and uses Groq to suggest a verdict and show matching quotes.

| Area | Status | What works today |
| --- | --- | --- |
| Issue data | Complete for the prototype | Collected 12,000 public VS Code issues and identified 116 usable duplicate pairs, above the target of 80. |
| Duplicate search | Complete for the prototype | Built keyword and AI similarity search. The demo reuses a saved search index so it can start without embedding the corpus again. |
| AI verdict | Working locally | Returns **duplicate**, **new**, or **unsure**. A duplicate verdict requires quotes from both reports. Short reports with no usable description receive an immediate request for details. |
| Local demo | Working and verified | Built the React form and FastAPI endpoint. Verified the flow with live Groq and checked the mobile layout. Search also works when Groq is unavailable. |
| GitHub workflow and hosting | Pending | Automatic intake, maintainer approval, GitHub posting, and a public deployment remain to be built. |

## Evaluation so far

- **Search:** On 24 held-out duplicate reports, AI search put the correct original in the top five **15 times (62.5%)**, compared with **9 times (37.5%)** for keyword search.
- **Early judge:** On the same 24 reports, the first judge chose **10 correct originals** and made **12 wrong duplicate picks**. Search had omitted the original in nine cases.
- **Revised judge:** On a smaller 12-case check, the latest judge found **3 of 4** correct originals, called **4 of 4** distinct bugs new, and asked for more detail on **4 of 4** sparse reports. It made **zero wrong duplicate picks in that check**. This small test reused some earlier examples. A larger fresh test is still needed to measure precision and recall.

## Remaining milestones

1. **Finish the triage suggestions.** Add issue type, priority, suggested labels, and an editable draft reply. Show them alongside the duplicate verdict in the local demo.
2. **Set up storage and background jobs.** Add Postgres with pgvector, database migrations, saved results, a job worker, and retry and caching behavior.
3. **Connect a GitHub sandbox.** Receive new issues through a signed webhook, avoid processing repeated deliveries, and show results in a maintainer review queue. Apply labels and post the reply after approval.
4. **Evaluate and harden the workflow.** Test with fresh reports and prompt-injection examples, measure model usage and memory, and decide whether the planned follow-up lookup for borderline cases improves results.
5. **Deploy and document the public demo.** Verify cold starts, add usage limits and CI, and publish the evaluation results and a short demo video.

## Changes to the build order

We switched from Bruno to VS Code after the Bruno sample yielded no usable duplicate pairs. We used a local snapshot and file-based search index to validate retrieval before setting up Postgres. We also built the paste-an-issue demo before GitHub automation so the core workflow could be tested in a browser.

See the [README](README.md) for local setup and the [original plan](AI_Issue_Triage_Agent_Plan.md) for architecture and detailed success criteria.
