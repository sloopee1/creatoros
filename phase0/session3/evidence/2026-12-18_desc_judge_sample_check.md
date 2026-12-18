# Check of the automatic judge on its fixed random sample of 24 frames (seed 1217)

Each line: frame, judge bits (setting match, action match, contradiction), then the assistant's own reading of the same two texts. The assistant did not look at the frames for this check; it compares the label with the model's words, as the judge did.

| Frame | Judge | Own reading | Disagrees with judge on |
|---|---|---|---|
| 112 | 010 | setting label is a shot type ("close-up"), not a place: label fault. Action matches | label |
| 006 | 110 | agree | none |
| 111 | 010 | same as 112 | label |
| 066 | 110 | agree | none |
| 107 | 110 | agree | none |
| 021 | 110 | agree | none |
| 086 | 110 | agree | none |
| 025 | 110 | agree | none |
| 056 | 100 | action matches (woman in pink/magenta, worried) | action |
| 067 | 100 | action close (box vs paper bag): small error, not a contradiction worth flagging | none |
| 063 | 100 | action too vague; judge right | none |
| 020 | 001 | "snowy landscape" is invented; setting otherwise right (car, daylight) | setting |
| 043 | 100 | action matches (man in white tank top, looking down / concerned) | action |
| 017 | 100 | "another person lies on the floor" is not in the label: contradiction missed by judge | contradiction |
| 084 | 001 | "seated around a table" vs "against the wall": minor contradiction; setting matches (interview room) | setting |
| 050 | 101 | umbrella vs awning: not a real contradiction; action matches | contradiction |
| 064 | 101 | "intently" vs "surprised": minor | none |
| 103 | 101 | straw hat vs fedora: real but minor; action matches | none |
| 009 | 110 | book vs printed page: minor | none |
| 000 | 110 | agree | none |
| 085 | 001 | as 084 | setting |
| 115 | 000 | setting compatible (outdoors), action matches | setting, action |
| 040 | 110 | agree | none |
| 008 | 101 | "talking on phone" is wrong (hand to head): real contradiction; judge right | none |

Own reading on these 24: action matches about 16 of 24 (67%) against the judge's 9 of 24; clear invented or wrong details in about 5 of 24 (21%) frames (020, 017, 008, 084, 085) against the judge's 8. Two labels (111, 112) use a shot type as the setting and should be fixed.

Conclusion: the judge is too harsh on actions and unreliable on contradictions, so the 47.5% action score understates the model. Even on the assistant's reading, actions (about 67%) and invented detail (about 20%) are well short of the 85% and 5% bars. Test E's description part stays FAIL.
