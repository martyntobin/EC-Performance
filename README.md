# East Coast Performance Planning System

The public landing page accepts account requests for a shared LNER and Network Rail workspace. An approver verifies the requester and issues a single-use activation link. The recipient sets their password from that link. The initial release contains account management and approvals. Planning records and operational data are outside this release.

## Render deployment

Deploy the included Blueprint from this repository. Supply a dedicated Atlas connection as the Render secret `MONGODB_URI`. Scope its user to `readWrite` on `east_coast_planning` and restrict Atlas network access to the service's outbound addresses. The service uses a single long-lived MongoDB client per process. Database indexes are created on startup. The readiness endpoint is `/health`. Use Render's generated `SECRET_KEY` and `ADMIN_SETUP_KEY`. Render supplies the canonical origin through `RENDER_EXTERNAL_URL`. Set `PUBLIC_BASE_URL` explicitly if using a custom HTTPS domain.

Open `/setup` using the setup key from the service's Environment settings, or use a private `/setup#<ADMIN_SETUP_KEY>` link. The browser reads the fragment locally and immediately removes it from the address bar; it is not sent in the page request. Keep this link private. Create the first administrator with your own email and password. Setup closes automatically after the first administrator is created. Remove the setup key after initialisation. The owner can designate further approvers from the active accounts list.

## Account administration

1. Requesters submit a name, email address and organisation. No password or session is issued at registration.
2. Administrators open **Account approvals**, check identity and need with an established contact and approve or decline.
3. After approval, use **Open email draft** to send the link to the registered address from your work mailbox. Sending is manual. Links expire after 24 hours. Reissuing an activation link invalidates the previous one.
4. Members can change their name or password. The reviewed organisation and email address remain fixed. Password recovery requests appear in the approval queue. Revocation blocks subsequent requests immediately, including requests using an existing session.
5. The first administrator retains control of reviewer appointments. The account system does not confer organisational identity from an email domain or a self-declared organisation.

## Local verification

Use Python 3.12 or newer and MongoDB. Install `requirements.txt`. Export the connection URI, database name, a random session signing key, an initial setup key and an HTTPS public origin. Run `gunicorn 'app:create_app()'` behind HTTPS. The production cookie is HTTPS-only.

Install `requirements-test.txt`, then run `python -m pytest`. By default tests use an isolated MongoDB test double. To exercise the same scenarios against real MongoDB, set `TEST_MONGODB_URI`. Each test creates and removes its own randomly named test database. Never point tests at a production service account.

## Brand assets

The train illustration is not displayed. Official logo files are served locally without alteration:

- LNER: https://cdn.prgloo.com/web/LNER/LNER-Logo.png (linked from https://news.lner.co.uk/resources).
- Network Rail: https://www.networkrailmediacentre.co.uk/Content/img/network-rail-logo.png (official media centre header asset).

The names and logos remain the property of their respective organisations.
