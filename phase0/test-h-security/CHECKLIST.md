# Test H: account security checklist

Prepared 17 Dec 2026. Nothing on your accounts or PC has been changed. Status: waiting on your five account actions and one decision.

The channels are worth more than the software. One Google sign-in owns all four, so that sign-in gets hardened before CreatorOS holds any permission to it.

## 1. Actions only you can take

Do these in the browser profile you keep for YouTube. About 30 minutes in total. Tell Claude "done" or "skipped" for each; never send codes, passwords or screenshots of recovery codes.

| # | Action | Where | Why |
|---|---|---|---|
| 1 | Run Security Checkup and clear every warning | myaccount.google.com, Security | Finds old devices, weak recovery and risky access in one pass |
| 2 | Add a passkey on your phone and a second passkey or a hardware security key as a spare. Keep 2-Step Verification on | Security, "How you sign in to Google" | A passkey cannot be phished. The spare stops a lost phone locking you out of four channels |
| 3 | Check the recovery email and recovery phone are current and yours alone. Create backup codes, print them, keep them off the PC | Same page | Recovery is the usual way accounts are stolen or lost |
| 4 | Remove third-party apps and devices you do not recognise or no longer use | Security, "Your connections to third-party apps and services", and "Your devices" | Old permissions are open doors |
| 5 | Make a separate Chrome profile used only for YouTube Studio and Google Cloud, with no extensions | Chrome, profile menu, Add | Extensions can read pages and cookies. A clean profile keeps the channel session away from them |
| 6 | Decide what to do about Windows 10 (see below) | | This PC signs in to the owning account |

Each channel is a Brand Account. Check in YouTube Studio, Settings, Permissions, that you are the only owner and no one else has a role.

### The Windows 10 decision

Measured on 17 Dec 2026: the PC runs Windows 10 build 19045.6466, an update dated 11 November 2025. Support for Windows 10 ended on 14 October 2025, so the PC appears to have had no security updates for about 13 months. Your choices:

| Choice | Effort | Risk left |
|---|---|---|
| Move the PC to Windows 11 | An evening. The processor is a Ryzen 5 5600, which Windows 11 supports; the upgrade tool will confirm | Lowest |
| Keep Windows 10 but sign in to YouTube Studio and Google Cloud only from a patched device, such as your phone | None today, some inconvenience | The PC still runs the production tools and the local files |
| Accept it as it is | None | Highest. An unpatched system is the easiest way to lose the session that owns the channels |

Recommended: Windows 11 before CreatorOS stores any channel permission. Until then, the second choice.

Advanced Protection (Google's strictest sign-in mode) is worth considering after step 2. It can block apps that are not verified by Google, which is what CreatorOS will be at first, so test the connection before enrolling.

## 2. Preparations Claude has completed

| Item | State |
|---|---|
| Secrets kept out of shared places | The upload test reads its client file from `C:\Users\hamda\CreatorOS-secrets`, outside the folder shared with Claude. The repository ignores client files, tokens, keys and `.env` files |
| Least privilege in the test | Test G asks for two permissions only: upload, and read the account. It saves no token and cancels its access when it ends |
| Wrong-channel guard in the test | Channel name check, then a typed YES |
| No credentials in chat | Every step is written so nothing secret is typed or pasted to Claude |
| No proxies, no scraping, no hidden ownership | Nothing in Phase 0 uses them |
| Rented machines | Each was created with an automatic stop and deleted after use. No account permission was ever placed on one |

## 3. Requirements for Phase 1

These are build requirements, drawn from blueprint v2 section 15 and from what Phase 0 measured.

| Area | Requirement |
|---|---|
| Permissions per channel | One connection per channel. Reading and publishing are separate grants: a read-only grant for analytics, and an upload grant used only by the publishing gateway |
| Storing permissions | Tokens are encrypted at rest with a key held outside the database. Only the YouTube gateway can decrypt them. Workers never receive a token |
| Worker isolation | Workers connect outwards only, have no database access, run only registered steps, and receive time-limited links to the files for one task |
| Rented machines | No account permission, API key or channel token ever goes to a rented machine. Each has an automatic stop time and a spend limit |
| Wrong-channel guard | Four checks before any publish: the job's channel, the token's channel as reported by YouTube, the title and thumbnail against that channel's style record, and a human confirmation while in supervised mode |
| Audit log | Append-only record of every sign-in, permission change, publish, delete, policy decision and spend. Readable by you; not editable by the application |
| Revocation | A written and rehearsed procedure to cancel one channel's permissions or all of them within minutes. Data from a disconnected channel is deleted within 7 days |
| Stop switch | One control per channel and one for the whole network that halts publishing and spending |
| Sign-in to CreatorOS itself | Passkey sign-in, a single owner role for now, sessions that expire |
| Software supply | Pinned dependency versions, one worker image built by us, scanned before use |
| Consent screen | Move the Google project from Testing to In production for personal use before real use, so sign-ins do not expire every 7 days |
| API data | Other channels' statistics expire within 30 days and no score built on them is stored |

## Pass condition

Items 1 to 5 confirmed by you, the Windows 10 decision made, and section 3 accepted as Phase 1 requirements.
