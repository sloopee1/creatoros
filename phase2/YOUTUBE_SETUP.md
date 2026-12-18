# Connecting your YouTube channels to CreatorOS (read-only)

What CreatorOS asks Google for: two read-only permissions and nothing else.

- `youtube.readonly`: see your channel's videos and their public counters.
- `yt-analytics.readonly`: see your YouTube Analytics (views, watch time, impressions, click-through rate, retention, traffic sources, countries).

It never asks to upload, edit, delete, comment, manage or see revenue. If Google ever hands back more than those two, CreatorOS refuses the connection and revokes it at once.

Never paste a key, secret or token into chat. Each one goes into CreatorOS's settings on the machine that runs it.

## Before you start (both are Phase 0 conditions)

1. Finish the account security checklist (`phase0/test-h-security/CHECKLIST.md`): the five account actions and the Windows 10 decision. No channel permission is stored before this.
2. CreatorOS must be running somewhere your browser can reach: your PC (`http://localhost:8000`) or the server, when hosting is approved. Google sends you back to that address after you approve.

## Steps (about 15 minutes, once)

1. **Google Cloud project.** At console.cloud.google.com, create a project named `creatoros`. This is the same project test G (the private test upload) needs.
2. **Turn on two APIs.** Go to APIs & Services, then Library. Enable **YouTube Data API v3** and **YouTube Analytics API**.
3. **Consent screen.** Go to APIs & Services, then OAuth consent screen (Google Auth Platform):
   - User type: **External**. App name: `CreatorOS`. Your email as support and developer contact.
   - Data access (scopes): add exactly `.../auth/youtube.readonly` and `.../auth/yt-analytics.readonly`. Nothing else.
   - Audience: add your Google account as a test user.
   - **Publish the app ("In production").** While it stays in "Testing", Google ends every authorization after 7 days and CreatorOS would ask you to reconnect weekly. Unverified is fine for personal use. You will see a "Google hasn't verified this app" warning when you connect. Click Advanced, then continue.
4. **OAuth client.** Go to Credentials, then Create credentials, then OAuth client ID:
   - Type: **Web application**.
   - Authorized redirect URI: `http://localhost:8000/youtube/callback` (on your PC), or the server's `https://.../youtube/callback` later.
   - Google shows a client ID and a client secret. Put them straight into CreatorOS's settings file on that machine as `CREATOROS_GOOGLE_CLIENT_ID` and `CREATOROS_GOOGLE_CLIENT_SECRET`, with the redirect URI as `CREATOROS_GOOGLE_REDIRECT_URI`.
5. **Token key.** CreatorOS encrypts the access it is given. Generate the key on that machine (`python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`) into `CREATOROS_TOKEN_KEY`. Keep a copy in your password manager: without it, stored connections cannot be opened and must be made again.
6. **Competitor figures (optional).** Your existing YouTube API key goes into `CREATOROS_YT_API_KEY` on that machine. It reads public data only.
7. **Record your consent** in CreatorOS (once, after step 1 of "Before you start"). Until then the connect button answers "needs approval".
8. **Connect each channel.** Each channel lives on its own Gmail (Hamdan's decision, 18 Dec 2026). On each channel's page, choose Connect YouTube (read-only). Google always asks which account to use: pick that channel's Gmail. The Cloud project itself belongs to a separate admin Gmail, not a channel account, so losing one channel account never takes the project down. CreatorOS checks that the channel you approved is the one you were connecting and refuses a mismatch.

Each channel is a separate connection. You can disconnect any one at any time. CreatorOS revokes it at Google immediately and deletes that channel's analytics at the next daily clean-up (Google's rule: within 7 days).

## What happens after

- Every hour: the public counters of each video in its first week (launch curves).
- Every day at 04:00 UTC: analytics for each connected channel. YouTube's figures run 48 to 72 hours behind; the newest days are marked provisional until they settle.
- Every day at 06:00 UTC: each connection is checked. Google's rules require confirming every 30 days that access is still granted; a connection that cannot be confirmed pauses and you are told.
- Quota: about 1 unit per 50 videos per snapshot, well inside YouTube's 10,000 units a day. CreatorOS stops itself at 9,000.
