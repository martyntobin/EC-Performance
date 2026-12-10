# Performance feedback

The public form and private conversations share the portal's existing Render web
service and database. No extra web service is required.

## Configuration

- `FEEDBACK_BASE_URL=https://feedback.ecperformance.co.uk`
- `FEEDBACK_PUBLIC_ENABLED=true` enables new public submissions. Default: disabled.
- `MAIL_FEEDBACK_ENABLED=true` enables opt-in acknowledgement, owner-allocation and staff-response emails through the
  existing Resend `RESEND_API_KEY` and `MAIL_FROM`. Default: disabled. Account and
  assignment mail switches remain independent.

Attach `feedback.ecperformance.co.uk` as a custom domain to the portal web service.
Create its CNAME to `east-coast-performance-planning-gzhh.onrender.com`, DNS only,
then verify the domain and certificate in Render. Check the workspace's custom
domain allowance first: Render charges for additional domains beyond the allowance.
Public-domain requests cannot reach login, account, planning or feedback staff routes.
The root redirects to `/feedback`; existing portal URLs are unchanged.

## Staff access and workflow

No users are automatically approved. The portal owner grants/removes Performance
feedback approval for active members or administrators (including themselves) in
Settings → Performance feedback approval. Administrator status alone does not grant
access. Revocation takes effect on the next request;
role changes to viewer or suspension also remove access. Permission changes are
recorded in security history. Feedback managers can access all feedback cases.

Each case has an F reference and Received, Investigating, Reviewed, Awaiting further
information or Closed status. Investigating and Awaiting further information save
directly without classification or review questions. Choosing Reviewed opens the
feedback category, findings and outcome form. The status changes only after the
review is completed and confirmed. Reviewed offers keep open or close. Closure requires
every linked action to be complete; the investigator can explicitly complete the
automatic review action using the findings as its completion comment. Other actions
must be completed separately. The confirmation step rechecks outstanding actions.
A closure response is required only when the submitter requested a response; staff
preview the recipient, message and attachments before choosing email or portal-only
delivery. Old Acknowledged, Investigate and Awaiting further details statuses migrate to the new
names once, with an audit entry and no email. New details
are highlighted independently of the status until staff save a review. Internal
notes and status history are never returned by the submitter-facing routes.

People who request a response receive an acknowledgement on submission with a
seven-calendar-day response target, calculated from the London submission date.
An allocation email goes to that same saved address when an owner is assigned or
changed. Name/email alone do not imply consent. Existing cases are not sent a
batch of historical acknowledgements when email is enabled.

Staff preview a reply and confirm its recipient before publishing it. Email mode
includes the response text and a link to provide further details. Delivery outcomes
are recorded separately from the conversation. Provider acceptance is not proof
of inbox delivery. Ambiguous requests are not automatically retried. Email updates
shows safe failure details (HTTP status or connection/timeout category, never the
provider error body). A failed acknowledgement can be retried after staff check
the provider and explicitly confirm the saved recipient; the original notification
identity and response deadline are reused. Concurrent or repeated clicks cannot
send a second retry. Account and assignment email settings are independent.

Private conversation links use case-scoped HMAC capabilities in URL fragments,
which are removed before POST redemption. They do not create portal accounts.
They expire after 180 days, extended by a published response. The raw private-link panel is hidden; email links retain access for follow-up.
A link holder can read and add to that case's public conversation. Email addresses are supplied by the submitter, not verified identities.
There is no email-based account lookup or unauthenticated case search.

## Attachments

Submissions, further details and staff replies accept up to five files, 10 MB per
file and 20 MB total. Supported formats are standard images (including HEIC), PDF,
modern Office documents, UTF-8/UTF-16 text and CSV. File extensions and signatures
are checked; macro-enabled Office files, embedded objects and archive bombs are
rejected. These checks are not an antivirus scan.

Files are separate private MongoDB documents, below the BSON document limit, with
only metadata stored on cases/messages. A download requires current access to the
case and a committed attachment reference. Draft response files are staff-only.
Downloads use attachment disposition, no-store and nosniff; they never render in
the portal origin. Deleted/expired cases cannot be accessed by submitters.
The larger multipart request limit applies only to feedback upload endpoints.
Email attachments are included only after explicit response confirmation; email
tests use a stub provider. Failed writes may leave unreferenced private blobs that
cannot be downloaded; retention/cleanup should account for these alongside cases.

## Linked work

Allocating an owner automatically creates one review action due on the original
response target. The owner needs a complete business profile. Reassignment transfers
the open action without restarting its deadline; completion requires a comment.
Completed review actions remain complete. Separate follow-up work is still available.

Create an Action, Risk or Problem Statement from a feedback case. Existing planning
forms and validation collect the missing assessment fields. Action owner and due
date are mandatory. Staff are warned that the new planning record is visible to
approved planning users; private correspondence and contact details are not copied.

Each case can create one additional record per type, alongside its automatic review action. Deterministic record IDs prevent duplicate
creation on retries. Record insertion precedes backlink/audit reconciliation so a
retry recovers from a partial write. Follow-up creation changes Received to
Investigating, never to Reviewed. Review outcomes that create work return to
the review confirmation after the normal creation form. The case shows the linked record's current status
and action deadline; staff decide when to mark the feedback Reviewed. The planning
record retains its source reference and creation audit, including when it is linked
to a plan. Assignment notifications are queued without delivery.

## Route overview and deletion

Authorised feedback managers see a Feedback map toggle. The map includes recorded
rail locations/manual pins, feedback statuses and headcode/operator pairs, and lists
unlocated cases without guessing their coordinates. The initial map data contains
no contact details or conversation text. Compact subject/status/owner details load
only when a pin or headcode is opened; permissions are checked again on every
request. Loading map data does not run feedback workflows or send email.

Reviewed cases can still be filtered on the map. Deleted cases are excluded from
pins, headcodes and fetched details. Confirmed deletion removes the case from the
inbox and revokes submitter access while retaining the audit and linked planning
records; it is not permanent data erasure. Linked work is completed separately.

## Validation and release

Use only local fixtures with `MAIL_ACCOUNTS_ENABLED=false`,
`MAIL_ASSIGNMENTS_ENABLED=false`, `MAIL_FEEDBACK_ENABLED=false`, and no production
database URI or Resend key. Email tests stub the provider. Run `python -m pytest -q`.
After deploying, inspect Render deployment and DNS/certificate status only. Do not
submit test feedback, send email, approve accounts or exercise private links on the
live application.
