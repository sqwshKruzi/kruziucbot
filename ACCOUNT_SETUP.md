# KRUZI UC — Telegram-only customer accounts

Customer accounts use Telegram only. There is no email/password registration and no SMTP or email-provider setup. Guest checkout remains available.

## How sign-in works

- In the Telegram Mini App, the app sends Telegram's signed `initData` to the server. The server verifies it using the existing `BOT_TOKEN`.
- On the website, customers use Telegram's official Login Widget. The server checks Telegram's signature and timestamp using the same existing `BOT_TOKEN`.
- The bot username is retrieved automatically from Telegram's `getMe` API. No separate username environment variable is needed.
- After sign-in, customer orders are linked to the Telegram account and appear in account history across devices. Guest orders from the current browser/device can be claimed when the customer signs in.

## One-time Telegram website setup

For the Telegram Login Widget to work on the website, Telegram requires the website domain to be registered with the bot:

1. Open Telegram and chat with `@BotFather`.
2. Send `/setdomain`.
3. Select the KRUZI UC bot.
4. Enter `kruziucbot.onrender.com` (or your custom domain if the shop uses one).

This is a one-time BotFather setting. Mini App sign-in itself does not need this website widget domain setting.

## Render configuration

No new Render environment variables are required. The feature uses the existing `BOT_TOKEN` and `DATABASE_URL`.

## Deploy and test

1. Merge this PR and wait for the Render deployment.
2. Open the Mini App through Telegram and test the account sign-in button.
3. Open the website, complete the one-time BotFather domain setup above, then test Telegram sign-in there.
4. Place a test order while signed in and confirm it appears in the account order history.

The PR includes source-level checks, but real Telegram authentication must be tested after deployment. Keep the existing bot token private; never paste it into chat or commit it to GitHub.
