# KRUZI UC customer account setup

The account feature supports optional email/password accounts and Telegram sign-in. Customers can link both methods to one account from account settings. Guest checkout and device-local order history remain available.

## Render environment variables

Set these in the Render service's Environment settings. Never commit credentials to GitHub.

### Email verification (required for email registration)
- `SMTP_HOST`: SMTP server hostname from your email provider.
- `SMTP_PORT`: usually `587` for STARTTLS or `465` for SSL.
- `SMTP_USER`: SMTP username.
- `SMTP_PASSWORD`: SMTP password or provider-issued app password.
- `SMTP_FROM`: verified sender address (often the same as SMTP_USER).
- `PUBLIC_BASE_URL`: `https://kruziucbot.onrender.com` (or your canonical custom domain).

Email registration sends a one-time verification link that expires after 30 minutes. Passwords are stored as salted scrypt hashes, not plaintext. Use a transactional email provider or an app password; do not put a personal mailbox password in the app.

### Telegram sign-in
- `BOT_TOKEN`: the existing Telegram bot token, used server-side to validate signed Telegram data. Do not expose it in frontend code.
- `TELEGRAM_BOT_USERNAME`: bot username without the leading `@`, used to render Telegram's website login widget.

For website login, open @BotFather, select the bot, use `/setdomain`, and register `kruziucbot.onrender.com` (and any custom domain you use). Telegram Mini App sign-in validates `Telegram.WebApp.initData` directly on the server.

## Database

At startup the app creates the account/session/email-verification tables and additively adds `user_id` and `pay_url` to existing orders. Existing guest orders can be claimed when the customer signs in on the same browser/device; subsequent orders are associated with their account.

## After configuration

1. Merge the account PR and wait for Render deployment.
2. Add the environment variables above in Render (use secrets for passwords/tokens).
3. Restart/redeploy the service.
4. Test email registration and the verification link using an email address you control.
5. Test Telegram sign-in in the Mini App and on the website after configuring the bot domain.

Email registration remains unavailable until SMTP settings are provided. Telegram sign-in requires the existing bot token and the bot username/domain configuration.
