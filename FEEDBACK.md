# Performance feedback

The public form and private conversations share the portal's existing Render web
service and database. No extra web service is required.

## Configuration

- `FEEDBACK_BASE_URL=https://feedback.ecperformance.co.uk`
- `FEEDBACK_PUBLIC_ENABLED=true` enables new public submissions. Default: disabled.
- `MAIL_FEEDBACK_ENABLED=true` permits staff-triggered notifications through the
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
access. Replies are configured to stay in the system; feedback emails remain disabled. Revocation takes effect on the next request;
role changes to viewer or suspension also remove access. Permission changes are
recorded in security history. Feedback managers can access all feedback cases.

Each case has an F reference and Received, Acknowledged, Reviewed or Awaiting
further details status. Marking Reviewed requires a review outcome. New details
are highlighted independently of the status until staff save a review. Internal
notes and status history are never returned by the submitter-facing routes.

Staff preview a reply and confirm its recipient before publishing it. Email mode
publishes the reply to the private conversation and sends only a notification and
private link to the original submitter address. No automatic receipt, status or
assignment emails are sent by feedback workflows. Notification acceptance does
not prove delivery. An uncertain provider outcome is displayed explicitly and is
not automatically retried. Check the provider before preparing another response.

Private conversation links use case-scoped HMAC capabilities in URL fragments,
which are removed before POST redemption. They do not create portal accounts.
They expire after 180 days, extended by a published response. Staff can replace a
link, immediately revoking previous links and submitter sessions. A link holder
can read and add to that case's public conversation; users are told to keep it
private. Email addresses are supplied by the submitter, not verified identities.
There is no email-based account lookup or unauthenticated case search.

## Linked work

Create an Action, Risk or Problem Statement from a feedback case. Existing planning
forms and validation collect the missing assessment fields. Action owner and due
date are mandatory. Staff are warned that the new planning record is visible to
approved planning users; private correspondence and contact details are not copied.

Each case can create one record per type. Deterministic record IDs prevent duplicate
creation on retries. Record insertion precedes backlink/audit reconciliation so a
retry recovers from a partial write. Follow-up creation changes Received to
Acknowledged, never to Reviewed. The case shows the linked record's current status
and action deadline; staff decide when to mark the feedback Reviewed. The planning
record retains its source reference and creation audit, including when it is linked
to a plan. Assignment notifications are queued without delivery.

## Validation and release

Use only local fixtures with `MAIL_ACCOUNTS_ENABLED=false`,
`MAIL_ASSIGNMENTS_ENABLED=false`, `MAIL_FEEDBACK_ENABLED=false`, and no production
database URI or Resend key. Email tests stub the provider. Run `python -m pytest -q`.
After deploying, inspect Render deployment and DNS/certificate status only. Do not
submit test feedback, send email, approve accounts or exercise private links on the
live application.
