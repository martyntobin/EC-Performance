# Deployment checks

- Validate changes locally with test fixtures and email delivery disabled or stubbed.
- Do not test the live application or exercise real accounts, approvals, activation links, emails or production data when pushing or deploying changes.
- After pushing, monitor the hosting provider's deployment status only.

# Live account actions

- Only use live approval, activation-link reissue or password-recovery buttons after the user explicitly confirms the account and recipient.
- General instructions to build, deploy or test do not authorize sending account emails or approving access.
