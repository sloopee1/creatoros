CreatorOS Phase 0, test D: blind voice comparison

18 short clips: 6 passages of the Character Trial EP02 narration, each read by three voices called X, Y and Z.
One of them is your current ElevenLabs voice. The other two are open voices that run locally at no cost per video.
X is the same voice in every clip. So are Y and Z. Which is which is sealed until you have scored.

How to do it (about 10 minutes of listening):
1. Use headphones. For each clip, play the three files in the order given in listening_sheet.csv.
2. Give each voice a score from 1 to 5 and note any word said wrong.
3. After all six clips, fill in part 2.
4. Send Claude the scores. Typing them in chat is fine, for example: "clip 1: X4 Y2 Z3".

script.txt has the words being read.
The file in the extra folder is NOT part of the blind test. It is what OpenVoice sounds like with its built-in voice,
which is female. To make OpenVoice read in a male voice it needs a recording of a man who has agreed to it.
All clips are loudness-matched to the same level.
