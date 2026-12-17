# Test G: one private upload through the YouTube API

Status: BLOCKED until a Google Cloud project exists. Nothing has been uploaded. Prepared 17 Dec 2026.

## What this test answers

Whether a video uploaded through the API by an unverified Google project is locked to private. YouTube's Data API revision note of 2 Nov 2026 says the lock was lifted; the videos reference page still showed the old notice on 17 Dec 2026. One real upload settles it.

## What you do (about ten minutes, once)

Never paste the client file or any code from Google into chat.

1. Open `console.cloud.google.com` in the browser profile you use for YouTube, signed in to the Google account that owns the channels.
2. Create a project named `CreatorOS`. If Google asks for a billing account, stop and tell Claude: this API is free and should not need one.
3. In "APIs and services", open "Library", find "YouTube Data API v3" and press Enable. Enable nothing else.
4. Open "OAuth consent screen" (it may be called "Google Auth Platform"). Choose user type External. App name `CreatorOS`. Use your own email for support and developer contact.
5. Leave the publishing status on Testing. Under test users, add the Google account that manages Character Trial.
6. Under "Clients" (or "Credentials"), create an OAuth client. Application type: Desktop app. Name: `CreatorOS test`.
7. Press "Download JSON". Create the folder `C:\Users\hamda\CreatorOS-secrets` and move the downloaded `client_secret_....json` file into it. That folder is outside anything Claude can read.
8. Tell Claude "project ready".

## What happens next, only after you say go

You double-click `run_upload_test.cmd` in the phase 0 folder. It:

1. Makes a 10-second colour-bar clip with a tone. No real footage.
2. Shows a Google sign-in link. You open it in the YouTube browser profile, pick the Character Trial account and approve two permissions: upload videos, and view the account.
3. Shows the channel name it is signed in to and waits for you to type `YES`. It refuses if the channel is not Character Trial.
4. Uploads the clip as private, with notifications off, titled "CreatorOS API test ... (private, safe to delete)".
5. Checks the video's status for up to two minutes.
6. Cancels the access it was given. No token is saved.
7. Writes `results\g_upload_evidence.json` with the channel, the video ID and every status it saw. No secrets are in that file.

Then you open YouTube Studio, find the test video and tell Claude what the Visibility column says: "Private" or "Private (locked)", and any notice.

It downloads one small container image (`python:3.12-slim`) and two Google libraries into a throwaway container. It changes nothing else on the PC.

## Limits and safeguards

| Item | Detail |
|---|---|
| Quota | One upload uses 1 of the 100 upload calls a day (own bucket since 1 Jun 2026, read 16 Dec 2026). Two list calls use 2 of 10,000 units |
| Token life | The project is in Testing, where sign-ins last 7 days. The test cancels its access at the end anyway |
| Wrong channel | Channel name checked against "Character Trial", then a typed YES |
| Failure | An API error is recorded with its status and reason and nothing is retried. If an upload stops half-way, delete the failed draft in Studio |
| Not done | No public or unlisted video. No change to existing videos. No delete: you remove the test video yourself |
| If Studio shows "Private" | A second, separate step can flip the test video to unlisted for a minute and back, to prove it is not locked. Only with your explicit go |

## Evidence to keep

`g_upload_evidence.json`, your reading of the Visibility column, and the date. A screenshot of the Studio row is useful but optional.

## Pass and fail

Pass: the upload succeeds, the video is private, and its lock state is recorded. Either answer about the lock is a pass for the test; it decides the publishing design, it does not fail Phase 0. Fail: the upload is rejected for a reason that also blocks ordinary use.
