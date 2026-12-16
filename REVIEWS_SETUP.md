# KRUZI UC review system setup

## Telegram channel setup

1. Add the existing KRUZI UC bot as an administrator in both Telegram channels.
2. In the public channel `@kruzistore_reviews`, grant the bot permission to post messages.
3. In the private moderation channel, grant the bot permission to post messages and receive channel posts.
4. While signed in as a channel administrator, publish this exact command as a post in the private moderation channel:

   `/setreviewchat`

5. The bot should reply in that channel: `Канал модерации отзывов KRUZI UC подключён.`

The public channel is configured as `REVIEW_PUBLIC_CHANNEL` (defaults to `@kruzistore_reviews`). If the public channel username changes, update that Render environment variable.

## Customer flow

- Only orders with status `completed` can submit a review.
- One review is allowed per order.
- Rating is 1–5 stars; comment is optional and limited to 1,000 characters.
- New reviews are sent to the private moderation channel.
- Only Telegram channel administrators can approve or reject a review.
- Approved reviews are published to the public channel and shown on the website and Mini App.
- Public reviews never include Player IDs, payment data, Telegram IDs, or order IDs.

## Notes

The moderation channel ID is stored in PostgreSQL when the bot processes `/setreviewchat`. To change it later, publish `/setreviewchat reset` in the currently configured private channel, then publish `/setreviewchat` in the new channel. No new bot token or payment credentials are required. The bot must remain an administrator in both channels.
