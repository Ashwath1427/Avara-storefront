# AVARA 1.3.3 early access — private setup

The storefront intentionally keeps the registration buttons disabled until these
Render environment variables are configured privately:

- `AVARA_EARLY_ACCESS_ENABLED=1`
- `AVARA_EARLY_ACCESS_SHEETS_WEBHOOK=<private Google Apps Script web-app URL>`
- `AVARA_EARLY_ACCESS_OWNER_EMAIL=<private owner notification address>`
- existing Brevo settings: `BREVO_API_KEY`, `BREVO_SENDER_EMAIL`
- `OWNER_CONTACT_EMAIL=<public AVARA support address>` for customer replies
- `AVARA_EARLY_ACCESS_IP_SALT=<random private value>`

The Google Apps Script web app must be owned by the AVARA owner, restricted to
the owner’s Google account, and append the received JSON fields to the private
spreadsheet named `AVARA — 1.3.3 Early Access`. Do not put the webhook URL or
any email credentials in the repository or frontend source.

After the owner verifies the sheet append and Brevo configuration, set the
enable flag, approve one real test email, and only then deploy the storefront.
