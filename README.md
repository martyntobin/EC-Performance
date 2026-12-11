# East Coast Performance Planning System

The public landing page accepts account requests for a shared LNER and Network Rail workspace. An approver verifies the requester and issues a single-use activation link. The recipient sets their password from that link. The workspace contains plans, milestones, risks, actions, opportunities and period business review (PBR) snapshots. Measures and their ingestion/calculations are intentionally excluded.

## Render deployment

Deploy the included Blueprint from this repository. Supply a dedicated Atlas connection as the Render secret `MONGODB_URI`. Scope its user to `readWrite` on `east_coast_planning` and restrict Atlas network access to the service's outbound addresses. The service uses a single long-lived MongoDB client per process. Database indexes are created on startup. The readiness endpoint is `/health`. Use Render's generated `SECRET_KEY` and `ADMIN_SETUP_KEY`. Render supplies the canonical origin through `RENDER_EXTERNAL_URL`. Set `PUBLIC_BASE_URL` explicitly if using a custom HTTPS domain.

Open `/setup` using the setup key from the service's Environment settings, or use a private `/setup#<ADMIN_SETUP_KEY>` link. The browser reads the fragment locally and immediately removes it from the address bar; it is not sent in the page request. Keep this link private. Create the first administrator with your own email and password. Setup closes automatically after the first administrator is created. Remove the setup key after initialisation. The owner can designate further approvers from the active accounts list.

## Account administration

1. Requesters submit a name, email address, organisation, function and sub-function from administrator-managed linked lists. No password or session is issued at registration.
2. Administrators open **Account approvals**, check identity and need with an established contact and approve or decline.
3. After approval, a configured account sender automatically emails the link to the registered address. Otherwise, use **Open email draft** to send it from your work mailbox. Links expire after 24 hours. Reissuing an activation link invalidates the previous one.
4. Members can change their name or password. Reviewed organisation details can be changed by administrators; email addresses remain fixed. Password recovery requests appear in the approval queue. Revocation blocks subsequent requests immediately, including requests using an existing session.
5. The first administrator retains control of reviewer appointments. The account system does not confer organisational identity from an email domain or a self-declared organisation.

## Automatic account emails

Verify your sending domain with Resend and add its authentication records in Cloudflare. Set `RESEND_API_KEY` as a Render secret, `MAIL_FROM` to an address on the verified domain (for example, `Performance Planning Portal <portal@ecperformance.co.uk>`), `PUBLIC_BASE_URL=https://portal.ecperformance.co.uk`, and `MAIL_ACCOUNTS_ENABLED=true`. Account sending is disabled by default and is independent of `MAIL_ASSIGNMENTS_ENABLED`; enabling approval emails does not send queued assignment notifications.

Approval, reissue and administrator-approved password recovery each submit one email to the account's stored address. Only delivery status and the provider message ID are stored; the activation token remains stored only as a hash. Provider acceptance is shown as queued, not delivered. A failed or unconfirmed submission keeps the private link and manual email draft available. There is no background retry of account emails: reissuing creates a new link and invalidates the old one.

## Local verification

Use Python 3.12 or newer and MongoDB. Install `requirements.txt`. Export the connection URI, database name, a random session signing key, an initial setup key and an HTTPS public origin. Run `gunicorn 'app:create_app()'` behind HTTPS. The production cookie is HTTPS-only.

Install `requirements-test.txt`, then run `python -m pytest`. By default tests use an isolated MongoDB test double. To exercise the same scenarios against real MongoDB, set `TEST_MONGODB_URI`. Each test creates and removes its own randomly named test database. Never point tests at a production service account.

## Brand assets

The train illustration is not displayed. Official logo files are served locally without alteration:

- LNER: https://cdn.prgloo.com/web/LNER/LNER-Logo.png (linked from https://news.lner.co.uk/resources).
- Network Rail: https://www.networkrailmediacentre.co.uk/Content/img/network-rail-logo.png (official media centre header asset).

The names and logos remain the property of their respective organisations.

## Planning setup and permissions

Configure Settings → Organisation lists first: organisations, their functions, then each function’s sub-functions. No functional structure is invented or populated from confidential example names. Existing accounts complete their profile; administrators can configure the lists without a complete profile. Archived list entries retain history and are hidden from new selections.

Administrators manage reference data, users and planning records. Members can create and edit planning records and append comments. Viewers can read and export but cannot mutate planning records. PBR generation additionally requires the PBR permission (administrators have it). Only the owner can appoint/change administrators. All approved users can view records across organisations; scope filters do not provide data isolation.

Records are revision-checked to reject stale updates. Status changes need an update note. Comments and audit events are append-only through the application. Administrators archive/restore records; plans cannot be archived while active linked records remain. No production sample planning records are seeded.

## Scoring contract

- Green = 1, Amber = 2, Red = 3. Individual plans use every unfinished milestone. Missing the current or original commitment beyond the configured grace period is Red; a later forecast or two or more period changes is at least Amber. Blocked plans are at least Amber. All-complete plans are Complete. No milestones or untouched future work without another concern is unscored. Review freshness is a separate signal.
- Not Started / Started On-Track / Complete milestones score Green. Delayed / Started - Minor Issue score Amber. Started - Major Issue / System Change - Overdue score Red.
- Aggregate Plans: Red when red milestones are **more than 20%**; otherwise Amber when red+amber are **more than 80%**. Counts include selected/previous-period milestones and all unfinished milestones across calendar boundaries, using date and baseline overrides.
- Residual risk score is impact × likelihood (each 1–5). Defaults: Red >=18, Amber >=11, otherwise Green. Aggregate Risks: Red if more than 50% are red; otherwise Amber if more than 20% are amber. Includes open risks whose dates overlap the selected period.
- Actions: Red if any unclosed action is overdue as of the London calendar date, otherwise Green. Future open actions are not overdue. Closed actions remain in the denominator.
- Overall retains the original relative weights 45:20:10 after removing Measures: Plans 60%, Risks 26⅔%, Actions 13⅓%. The weighted 1/2/3 score rounds to the nearest integer, halves upwards. No additional worst-category override is applied. Component scores remain visible.
- An empty category is unscored; overall stays unscored if any category has no data. Missing data is never silently Green or redistributed among other categories.
- Settings permit threshold, relative weight and grace-period changes. Saved PBR reports preserve the rules and values at generation. Live historical-period views use current record status, not reconstructed historical state.

## Periods and operational limits

Reference periods for financial years ending 2025–2029 are seeded once from the [ORR railway period calendar](https://dataportal.orr.gov.uk/media/2250/railway-period-dates.ods). Administrators maintain subsequent periods. Dates and period numbers are validated; overlapping periods are rejected. Financial year means the year ending in March. Existing period edits are preserved across deployments.

Any unfinished milestone becomes System Change - Overdue after period-end plus three grace days. Reconciliation runs on authenticated workspace access, with an idempotent version check and a system comment. It does **not** run unattended while the free web service sleeps. A dedicated scheduler is not configured.

Account activation, period reminders and overdue action reminders use manual email drafts. No SMTP provider, automated email sending or delivery tracking is configured. The two reminder templates can be edited and drafts prepared for assigned users. Nothing is sent by the server.

PBR reports provide an executive performance summary, up to four achieved activities (one entry initially, with an add button), two planned activities, two pieces of feedback/questions/challenges and up to four highlighted risks. The generation form defaults to the user's business and business area. The compact risk selector searches that scope, with an explicit wider search for other business areas. Selected risks are captured separately from the business record snapshot, so external risks do not change the area's RAG totals. Printed reports and JSON preserve all narrative sections; CSV contains business records plus highlighted risks. Older snapshots retain their combined achievement/action section. Reports are versioned and immutable. Snapshot generation is a sequential read, not a multi-document transactional database snapshot; use a reporting cut-off when users are editing concurrently. External reporting URLs are configurable; existing Tableau dashboards are not automatically connected. CSV exports escape formula prefixes. Opportunity statuses are New, Under review, Accepted, Not progressing and Delivered; these are explicit new defaults where the supplied guide did not enumerate choices.

## Verification coverage

Automated tests cover approval/activation/recovery/revocation, CSRF, hierarchy parent validation and archiving, all planning page renders, linked CRUD, append-only comments, optimistic concurrency, overdue idempotency, strict RAG boundaries, weighted rounding, viewer restrictions, PBR permission/versioning/snapshot preservation, unsafe URLs and settings permissions. Tests use an isolated MongoDB test double unless a dedicated test MongoDB URI is supplied.


### Email ownership and navigation
Owners can be searched by name/email or entered as an email address. Assignments to unregistered addresses link only after administrator approval and account activation; registration alone grants no records or access. Notifications are stored durably with assignment events and shown to administrators under Settings → Assignment notifications. Sending is disabled by default. Future Resend setup requires `MAIL_ASSIGNMENTS_ENABLED=true`, `RESEND_API_KEY`, `MAIL_FROM` from a verified domain, and `PUBLIC_BASE_URL`. No credentials belong in source control. Provider acceptance is not delivery confirmation; retries reuse the same payload and idempotency key, and stop before the provider's 24-hour window expires.

Milestones are managed from Plans; old standalone list/new links redirect to Plans. Breadcrumb ancestors link back to the workspace. Organisation settings include passenger operating brands and freight operators and an Add new organisation form. Seeding preserves existing IDs, edits and archived entries. Administrators define functions/sub-functions for each new organisation. Operator sources checked 4 December 2026: https://www.nationalrail.co.uk/travel-information/find-a-train-company/ and https://dataportal.orr.gov.uk/statistics/external-links/industry-groups-and-operators/ and https://www.orr.gov.uk/rail/health-safety/laws/rogs/certificates-authorisations/mainline .


### Plan timeline
The plan page replaces inline comments with a Comments pop-up, supporting adding and reading comments without navigation. Its date-proportional SVG timeline uses administrator-configured rail periods and financial years. Milestones occupy their whole completion period (no invented exact due date); risks span their recorded start/end; actions use due-date diamonds. The plan span is explicitly derived from linked records, not a separately committed plan date. Archived children are excluded; closed/completed records remain visible with dashed outlines. Missing calendar coverage is flagged. Chart links open record quick views, and the chart refreshes after pop-up saves.

### Power BI reporting feed
Administrators open `/planning/powerbi` to generate/rotate/revoke the dedicated reporting password. No password is enabled by deployment. Only a SHA-256 digest of the random 384-bit key is stored. Use HTTPS Basic authentication with username `powerbi` at `/reporting/v1/data`; keep credentials in Power BI data-source settings, never in M code. Anyone holding the key can read all active reporting records across organisations. This is not per-user row-level security.

The feed returns flat `records`, `periods`, `system_models`, a column contract for empty record sets, current rules, and refresh timestamps. It reuses the portal's scoring functions and computes overdue milestones in memory without writing source records. It excludes user documents, passwords, tokens, email addresses, comments, free-text descriptions and audit history. Archived records are excluded. Current data is not historical trend data; use immutable PBR snapshots for historical reporting. The endpoint is read-only and only supports GET/HEAD. The web route is tested independently of Atlas SQL.

Power BI Desktop: Get data > Web > feed URL > Basic credentials. Transform the returned tables; relate records.period_id to periods._id and records.system_model_id to system_models._id. Publish to the intended workspace, configure Basic data-source credentials and privacy level, verify Refresh now, then configure the refresh schedule. Workspace policy, licensing, gateway requirements and successful service refresh must be verified in the actual tenant. The portal does not imply or configure a Power BI refresh schedule. Credential rotation requires updating Power BI's saved password.

### Problem statements
Opportunities are now labelled Problem Statements; existing records retain their IDs and legacy content. New statements require WSM/LDG area, supplied organisation, raised-by/date, problem text, five impact levels and effort 1–10. Evidence is optional. No combined score or quadrant is invented without an agreed scoring rule. Supplied operator names map to the existing organisation directory. WSM maps to System Performance Model: Fixed Infrastructure→Fixed Assets; Ops Plan→Operating Plan; External→External Factors; Performance Management→Performance and Change Management; Fleet/People/Recovery retain their names.

Create into plan opens a prefilled form. Ownership and function/sub-function must be completed under normal plan validation. The source assessment is retained on the plan. On save a revision-checked source claim holds the prepared plan; a deterministic insert-only plan ID permits safe retries. The source closes only after the plan exists; links work in both directions. If interrupted, use Finish creating plan to resume the saved conversion. Pending conversions and converted statements cannot be edited. Duplicate requests return the existing plan. No record is deleted. Power BI/CSV expose source links and the new statement fields.


### Delivery assurance and periodic reviews
Needs attention shows active plans with overdue linked work, missed original commitments, later forecasts, two or more period changes, blockers, high risks, missing ownership/milestones and stale reviews. Filters cover all/mine, organisation, model category, source LDG area and attention reason. Plans without a recorded area appear under Not classified. Standalone risks/actions are also surfaced unless a plan-only area/category filter is applied. Completed milestones retain historical slippage reporting but do not remain active overdue alerts.

Update my plans is restricted to the Responsible user. An email assignment matches only while no user ID has been assigned; Accountable and Performance lead roles alone do not grant periodic review access. The wider My plans view still includes all three roles. Review forms record progress, next step and blocker, or an explicit Reviewed — no change. Owner confidence is retired from forms, active assurance checks and current exports; historical audit entries remain unchanged. Explicit review timestamps alone reset freshness; ordinary edits and automatic events do not. Review is due after the duration of the rail period containing the last review/creation date, with a 28-day fallback outside the calendar. Reasons and reviews enter the existing audit history and subscription change reports.

Save selected reviews saves each selected plan separately. Revision/assignment checks are repeated on write; one failure does not stop the other selected plans, and failed form entries remain in the browser. A retry after an uncertain save receives a revision conflict rather than duplicating the review. No multi-plan atomic save or background notification job is implied. Power BI/CSV expose assurance signals; subscription workbooks also show review narratives.

### Route overview
The Route overview groups non-archived plans, risks and problem statements by recorded area, including Scotland and Whole Route. Records without an area remain visible in a separate group. Counts are per record (including both a converted statement and its plan); Whole Route records are counted once. The schematic is not a geographic pin map. Area selection narrows the table; the schematic counts follow all other filters. Status filters can include closed/completed records. Specific locations and headcodes are searchable text; headcodes do not imply a geographic area.

Plans and risks can record an optional area, specific station/junction/section and multiple headcodes. Plans inherit blank values from the source assessment; linked risks inherit blank values from their plan. A different explicit area prevents a specific location from being inherited from another area. Geography and headcodes are included in current exports, and changes use the existing revision checks and audit history.

### Record references, closure and progress reporting
Records retain their internal IDs and relationships. Public references use separate immutable sequences (`P0001`, `M0001`, `R0001`, `A0001`, `PS0001`). `planning_counters` holds each `record-ref-<kind>` sequence and must be included in database backups/restores. A partial unique index prevents duplicate reference strings; concurrent allocation may leave harmless gaps. Existing records were backfilled without changing revisions, statuses, comments or audit events. New records, initial milestones, quick-add milestones and problem conversions allocate references automatically. Breadcrumbs use these references; original import identifiers remain background provenance.

Risk and action lists/CSV exports default to open work independently of the mine/all ownership toggle. Status filters can retrieve closed/completed records. `Close risk` and `Complete action` require a nonblank comment on the server and use optimistic revision checks. The status, closure metadata, comment and audit entry are written atomically; no mail is queued by this operation. For compatibility, completed actions retain the internal status `Closed` and display as `Complete`. Reopening through Edit requires a comment, clears current closure metadata and retains the original closure history. Plan audits include linked-record changes. Power BI receives references and closure timestamps/actor IDs, but not free-text closure comments; those remain in the portal audit and existing authorised CSV/Excel outputs.

The personal overview uses compact full-width lists. Organisation/function/sub-function browsing filters only offer units used by non-archived records (plus an explicitly selected value); creation and editing retain all available choices.

`/planning/progress-report` provides an authenticated current portfolio snapshot, scoped to whole route or the user's plans/linked work and owned risks/actions, optionally by area. It includes RAG, forecast-period charts, priority plans, delivery issues, open risks, dated completions and changes. Selecting a period does not reconstruct historical RAG. Import timestamps and undated comments are excluded from dated progress; completed milestones without a reliable completion date are counted separately. The report is printable using the browser's Print / save PDF function and uses the same milestone/slippage rules as operational screens.

### Security history

Settings → Security history is restricted to administrators. A separate `security_events` collection records access requests, successful and failed sign-ins, sign-outs, activation/recovery redemption, account approval/reissue/recovery/revocation, permission changes and reporting-credential changes. It stores UTC time, result/HTTP status, authenticated actor and target identifiers, and before/after role, account status and PBR access. Submitted email addresses are bounded, unverified input; recovery events do not confirm account existence. Passwords, password hashes, setup keys, activation tokens, session credentials, reporting keys and request bodies are excluded. There is no application route to edit/delete events; database administrators can still modify this collection, so this is not a tamper-proof external audit archive. Include it in backups and apply organisational retention policy. Existing activity is not backfilled. If event storage fails, a fixed error is logged for investigation without reversing an already completed account action. External alerting/immutable log forwarding remain separate operational work.

## Performance feedback

The public form uses `FEEDBACK_PUBLIC_ENABLED=true` and `FEEDBACK_BASE_URL=https://feedback.ecperformance.co.uk`. Only active portal members explicitly granted **Performance feedback approval** can manage feedback; the portal owner grants this permission in Settings. Name and email are optional unless the submitter requests a response. Locations and headcode/operator pairs use the same reference lists as planning.

`MAIL_FEEDBACK_ENABLED=true` enables feedback emails using the existing verified `MAIL_FROM` and `RESEND_API_KEY`. It is independent of account and assignment emails. Only an explicit response request authorises a feedback email. New public-form submissions receive an acknowledgement with a response target seven calendar days after the London submission date. Assigning or changing an owner sends an allocation update to the stored submitter address. Staff responses still require review and explicit confirmation, and include the response text in the email. Email links support secure further details; raw private-link panels are not shown.

Authorised feedback users can select **Record feedback** in the inbox to record feedback received by email, phone, meeting, in person or another channel. The entry retains its received date, source, recording user, optional contact details, region, rail location, headcode/operator pairs and private attachments. Name and email become mandatory if a response was requested. The response target is seven calendar days after the received date. Saving a manual entry does not send an acknowledgement; later allocation updates and staff responses follow the recorded response preference. A signed form identity prevents repeat submissions from creating duplicate cases.

**Review feedback → Linked work** searches existing plans, risks, problem statements and actions by reference or title. Multiple records of the same type and mixed types can be linked, and one record can support several feedback cases. Linking is saved immediately and audited on both sides without changing ownership, dates or status. Existing associations can be removed without deleting the work; records created from a feedback case retain their source link. **+ Create new** saves unfinished review answers and response attachments, opens the chosen record form, and returns to the review after creation. Plans can include initial milestones. Creation retries repair interrupted saves without duplicating records. Every linked outstanding action prevents closure, including actions linked from existing work; closed feedback must be reopened before its completed actions can be reopened.

Allocation creates one linked review action, owned by the feedback owner and due on the original response target. The owner needs a complete business profile. Reassigning transfers the existing open action without resetting its due date. Completion requires a comment; changing feedback status alone does not complete the action. Completed review actions are not reopened by reassignment. Additional actions, risks or problem statements can be created separately.

Allocation intent and notification identifiers are persisted before external work. Interrupted action creation is repaired on the next authorised case visit or submission retry. Email sending claims each notification once and uses a stable provider idempotency key. Email updates appear alongside management changes in **Internal notes and audit history**, newest first, including provider acceptance or an unconfirmed result. Ambiguous sends are not automatically retried. Staff can check provider records and explicitly confirm a failed acknowledgement retry; it retains the original target and notification identity. Enabling feedback email does not backfill acknowledgements for existing cases.

**Delete feedback** requires confirmation and a current record revision. It hides the case from the inbox, revokes submitter access and prevents further responses or conversions. It retains the record and deletion audit in the database; it is not permanent erasure of personal information. Linked planning work keeps its status and must be completed separately. Deleting feedback does not send email.

Feedback also appears as a separate Route overview layer for users with Performance feedback approval. It uses recorded locations, statuses and headcode/operator pairs, with details loaded on click. Submitter contact details and conversations are excluded from map data. Deleted cases are excluded and map requests never trigger email or action creation.

The feedback detail page stacks Submitted feedback, Manage feedback and Follow-up work at full width. **Conversation with sender** opens a keyboard-accessible dialog containing the original submission, message history, response form and attachments. Sender messages appear in left-hand grey chat bubbles; team replies appear in right-hand blue bubbles, with unsent drafts separately marked in amber. Closing and reopening it retains unsent text and selected files; sharing still requires the existing response review and confirmation. Without JavaScript, the conversation remains available inline below the management panels.

Plans, Risks and Problem Statements support **View on map** / **View as list**. The map uses the same query as the list, including mine/all, status, business, category, search and archive filters, across every result page. Only that record type is plotted. Missing coordinates remain available in the unpinned-record list. Pin details load on demand and recheck the same filters; return links preserve map mode.
