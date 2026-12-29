CreatorOS on this PC (Docker Desktop must be open)

ONCE
 1. Put the Google client file (client_secret_....json, downloaded in Google Cloud) in this folder.
 2. Double-click SETUP.cmd. Type your email. It writes .env with new random secrets.
    Copy the CREATOROS_TOKEN_KEY line from .env into your password manager.
 3. Double-click START.cmd. The first start builds CreatorOS (a few minutes). Two browser tabs open.
 4. Tab http://localhost:1411 (Pocket ID, the sign-in service):
      - create your account with THE SAME email as in step 2, and add a passkey (Windows Hello is fine);
      - open the OIDC Clients section, add a client named CreatorOS,
        callback URL http://localhost:8000/auth/callback, save;
      - keep that page open: it shows the client ID and secret.
 5. Double-click SIGNIN-CLIENT.cmd and paste the client ID and secret into that window
    (into this PC only, never into a chat).
 6. Open http://localhost:8000 and sign in with your passkey. You should see Character Trial
    with its two published episodes.

FIRST CHANNEL CONNECTION
 7. Make sure Character Trial's Gmail has 2-step verification on and is a test user in Google Cloud
    (Google Auth Platform > Audience > Test users).
 8. On the page, click "I have done the security checklist".
 9. On Analytics, click "Connect Character Trial to YouTube", pick that channel's Gmail,
    then Advanced > Go to CreatorOS, approve the two read-only permissions.
10. Click "Fetch now". Then tell Claude it is done.

PHASE 3 TEST (production engine; nothing is uploaded or published)
11. After START.cmd, double-click PHASE3-TEST.cmd. It makes a short test episode and starts two test
    productions that render on this PC (a few minutes). Open http://localhost:8000/productions
    and click each one to review it. The voice is a robotic placeholder on purpose.

UPDATES
 Double-click UPDATE.cmd. It backs up the database, rebuilds, adds the channel settings, tries the footage
 sources once, and puts the clip fetcher in charge of itself (it then starts whenever you sign in to Windows).

FOOTAGE
 Shared > Production engine > Footage finder takes a script and finds or makes a picture for every line by itself. It uses openly
 licensed files and original visuals. It never asks YouTube. The clip fetcher is a separate program that works
 only through your own HQ\tvclips\queue.txt, updates itself, and stops asking when YouTube refuses.

WHERE THINGS ARE
 The bar at the top picks a channel, or all of them. The menu on the left follows it: Overview, Calendar, Videos, Ideas,
 Review, Publishing, Analytics, Experiments and lessons. Under "Shared by all channels" are the production engine, clips,
 shorts, automation, system and research records. All times are Sydney times.

YOUR CONTROLS
 Open a video (from Morning, Calendar or Videos) to get its upload pack, move, swap or skip it, refuse its topic, put it
 first, ask for a change in your own words, or mark it as uploaded. Pause everything on Morning, or one channel on its own
 page. CreatorOS does at once what it can. What needs Claude waits for Claude's next run, and the page says when that is.
 The first time, press Allow it under Switches on Morning to let CreatorOS voice videos from credits you already have.
 A folder you drag to "2 Uploaded" counts as uploaded by itself.

WHAT WAS SAID, WHAT HAPPENED
 Claude writes down what each video should do before it goes out. CreatorOS locks that by its own clock and sets it beside the
 result: on the video's page, on Analytics, and under Experiments and lessons. After 7 and 28 days it names the first weak step,
 or says nobody can tell yet. Tests and lessons Claude suggests wait there for your button. Nothing becomes a rule by itself.

TALK TO CLAUDE
 The button at the top right of every page opens a chat with Claude about your plan, videos and figures. Set it up once with
 "Set up Claude chat" in 0 START HERE: it installs Claude Code, Anthropic's own program, if it is missing, and opens their
 sign-in. It uses your own Claude plan and its limits, never a key. Claude can only read. A change it suggests is a card, and
 nothing happens until you press it. A small hidden helper carries the messages; START.cmd and UPDATE.cmd start it, STOP.cmd stops
 it. After a restart of the PC, run Start CreatorOS once. System, Health shows whether it is running.

EVERY DAY USE
 Open http://localhost:8000. Morning says what needs you and how each channel stands this week. You upload and schedule
 finished videos yourself.
 START.cmd starts it, STOP.cmd stops it (data is kept). It measures only while it runs.
 In Testing mode Google ends each channel connection after 7 days: click Connect again.

Everything listens on this PC only (127.0.0.1). Nothing here can upload to or change YouTube.
