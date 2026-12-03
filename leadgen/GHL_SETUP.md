# GoHighLevel setup for the Spotlight lead engine

One-time setup (about 20 minutes), then a 2-minute import per lead file.
Every CSV from `leadgen` already carries these tags and fields, so nothing
needs mapping by hand after step 1.

> Ground rule: these automations never text or email prospects. They only
> assign, create tasks, and move pipeline stages. Reps make the first contact.

---

## 1. Create the custom fields and tags (one command)

GoHighLevel can only map CSV columns to custom fields that already exist.

1. Create a **Private Integration** token: in the sub-account, go to
   *Settings → Private Integrations → Create new integration*. Give it these
   scopes:
   - `locations/customFields.readonly`
   - `locations/customFields.write`
   - `locations/tags.write`
2. Run the setup:

   ```bash
   export GHL_PRIVATE_TOKEN=...   # the token from step 1
   export GHL_LOCATION_ID=...     # Settings → Business Profile → Location ID
   python -m leadgen.ghl setup            # dry run: shows what it will create
   python -m leadgen.ghl setup --apply    # creates the missing fields and tags
   ```

It is safe to re-run: fields and tags that already exist are skipped.

### What it creates

**Contact custom fields** (named exactly like the CSV headers):

| Field | Type | Field | Type |
|---|---|---|---|
| Business Category | Text | Owner / Decision Maker | Text |
| Lead Priority (A/B/C) | Text | Activity Evidence | Large text |
| Opportunity Score (0-100) | Number | Permits (12 mo) | Number |
| Website Status | Text | Growth Signal | Large text |
| Website Evidence | Large text | Sales Opener | Large text |
| Google Rating | Text | Source URLs | Large text |
| Google Review Count | Number | Discovery Date | Text |
| Google Business Profile | Text | Lead Batch | Text |
| Facebook, Instagram, LinkedIn, Other Social | Text | Lead ID | Text |
| Call Attempts | Number (used by workflows) | | |

**Tags.** Tags are finite, so smart lists and triggers stay clean.
Unbounded values (city, score, batch) live in fields instead.

| Group | Tags |
|---|---|
| Every import | `sl-lead` |
| Priority | `sl-priority-a` (score 65+), `sl-priority-b` (55-64), `sl-priority-c` |
| Website gap | `sl-site-none`, `sl-site-social-only`, `sl-site-broken`, `sl-site-parked`, `sl-site-outdated`, `sl-site-free-builder`, `sl-site-ok`, `sl-site-unchecked` |
| Growth | `sl-growth-permits`, `sl-growth-new-business` |
| Contactability | `sl-has-email`, `sl-has-owner` |
| Industry | `sl-ind-<industry>`, e.g. `sl-ind-roofing`, created on import |
| Outcomes (reps add these) | `sl-called`, `sl-no-answer`, `sl-interested`, `sl-not-interested`, `sl-bad-number`, `sl-unreachable`, `sl-dnc` |

---

## 2. Pipeline (manual, 2 minutes)

Go to *Opportunities → Pipelines → Add pipeline* and name it **Spotlight
Prospecting**. Add these stages, in order:

1. New Lead
2. Attempting Contact
3. Connected
4. Discovery Call Booked
5. Proposal Sent
6. Won
7. Lost / Not a Fit

---

## 3. Workflows: paste each prompt into the Workflow AI Builder

Go to *Automation → Workflows → Build using AI*. Paste one prompt per
workflow, review the draft it generates, then publish.

### W1. Lead intake and routing

```
Name: SL - Lead Intake.
Trigger: Contact Tag Added, tag = "sl-lead".
Actions:
1. Create or update an opportunity in pipeline "Spotlight Prospecting", stage "New Lead",
   opportunity name = {{contact.company_name}}, status Open.
2. Assign the contact to a user with round robin across the sales team (only if unassigned).
3. If/Else on contact tags:
   - Has tag "sl-priority-a": create a task for the assigned user, title "Call {{contact.company_name}} (A lead)",
     description = the contact's custom field "Sales Opener" followed by "Website Evidence", due today;
     then send an internal notification to the assigned user: "New A lead: {{contact.company_name}}".
   - Has tag "sl-priority-b": create the same task, due in 2 days.
   - Otherwise: no task (C leads are worked from the smart list).
Do not send any SMS, email, or call to the contact. Internal actions only.
```

### W2. Call outcome: no answer

```
Name: SL - No Answer.
Trigger: Contact Tag Added, tag = "sl-no-answer".
Actions:
1. Remove tag "sl-no-answer" (so it can be added again next attempt).
2. Math operation: add 1 to custom field "Call Attempts".
3. Move the opportunity in "Spotlight Prospecting" to stage "Attempting Contact".
4. If "Call Attempts" is greater than or equal to 3: add tag "sl-unreachable",
   move the opportunity to "Lost / Not a Fit" with lost reason "Unreachable", end.
5. Otherwise: create a task for the assigned user "Retry call: {{contact.company_name}}", due in 2 business days.
Internal actions only. Never message the contact.
```

### W3. Call outcome: interested

```
Name: SL - Interested.
Trigger: Contact Tag Added, tag = "sl-interested".
Actions:
1. Move the opportunity in "Spotlight Prospecting" to stage "Connected".
2. Create a task for the assigned user: "Book discovery call with {{contact.company_name}}", due tomorrow.
3. Send an internal notification to the assigned user and the account admin:
   "Interested: {{contact.company_name}} ({{contact.phone}})".
Do not message the contact automatically.
```

### W4. Call outcome: not a fit

```
Name: SL - Not a Fit.
Trigger: Contact Tag Added, tag is any of "sl-not-interested", "sl-bad-number".
Actions:
1. Move the opportunity in "Spotlight Prospecting" to stage "Lost / Not a Fit",
   lost reason = the tag that was added.
2. Mark all open tasks for this contact as completed.
3. Remove the contact from all other "SL -" workflows.
```

### W5. Do not contact

```
Name: SL - Do Not Contact.
Trigger: Contact Tag Added, tag = "sl-dnc".
Actions:
1. Enable DND (Do Not Disturb) on all channels for the contact.
2. Move the opportunity in "Spotlight Prospecting" to "Lost / Not a Fit", lost reason "Do not contact".
3. Mark all open tasks for this contact as completed and remove the contact from all workflows.
```

Also add the business's name or phone to `leadgen_data/suppress.txt`, so the
lead engine never exports it again.

---

## 4. Smart lists (manual, 5 minutes)

Go to *Contacts → Smart Lists*. Each list is a filter that you save:

| Smart list | Filter |
|---|---|
| SL 1 - A leads to call | Tag is `sl-priority-a`; tag is not `sl-called`, `sl-dnc`, `sl-unreachable` |
| SL 2 - B leads to call | Tag is `sl-priority-b`; same exclusions |
| SL 3 - No website | Tag is `sl-site-none` or `sl-site-social-only` |
| SL 4 - Broken / outdated site | Tag is `sl-site-broken`, `sl-site-parked` or `sl-site-outdated` |
| SL 5 - Growing businesses | Tag is `sl-growth-permits` or `sl-growth-new-business` |
| SL 6 - Has email | Tag is `sl-has-email` (for manual one-to-one follow-up only) |
| SL 7 - Current batch | Custom field "Lead Batch" contains the batch you are working |

Sort A/B lists by "Opportunity Score", highest first.

---

## 5. Importing a lead file (every time)

1. *Contacts → Import → Upload* the CSV from `leadgen_output/`.
2. Map the standard columns (they auto-match): Company Name, First/Last Name,
   Phone, Email, Address, City, State, Postal Code, Country, Website, Tags,
   Source.
3. Map every other column to the custom field with the same name. On the
   first import, save the mapping so later imports are one click.
4. Choose "Create and update contacts" (phones are E.164, so duplicates merge).
5. The `sl-lead` tag fires workflow W1: opportunities are created, leads
   assigned, and tasks created.

---

## 6. Rep workflow (the efficiency loop)

1. Open the **SL 1 - A leads to call** smart list. Read the "Sales Opener"
   and "Website Evidence" fields, then call.
2. Tag the outcome: `sl-called` plus `sl-interested`, `sl-not-interested`,
   `sl-no-answer`, `sl-bad-number` or `sl-dnc`. The workflows handle the
   rest.
3. When the A list is empty, move on to the B list, then the C list.

## Compliance

- **Do Not Call:** before calling, scrub phone numbers against the National
  Do Not Call Registry. Many small-business numbers are owners' mobiles.
- **Opt-outs:** honour opt-outs immediately with `sl-dnc`.
- **No automated texts or emails:** don't send them to these contacts without
  consent.
