"""Makes a finished video from one job folder, by itself, on this PC.

Claude does the thinking and leaves a job in episodes/_jobs/<slug>/. From there everything happens here: voice, cut,
captions and graphics, sound, a look at every frame, thumbnails, the post pack, and delivery to episodes/<slug>/, marked
as waiting for its check. No AI model runs in here, nothing is uploaded, and it has no database access and no YouTube
sign-in: it reads and writes files, and buys voice only from credits that are already paid for.

    places.py   every path and setting that belongs to this PC (the one file to look at when moving to a server)
    job.py      the job's format, and the strict check with a plain reason for each refusal
    plan.py     voice timings and chosen shots -> a plan that is exact to the frame
    cut.py      the plain cut, one piece for each line, each piece kept by what is in it
    cards.py    Kenji's look: tilted frames, hand lettering and icons on a dotted background
    speech.py   the voice, never bought twice
    thumbs.py   the thumbnails
    pack.py     the post pack
    run.py      does all of it in order, and carries on after a restart
"""
