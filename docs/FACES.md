# Release Me — finding and grouping faces

Faces are found and matched on our own servers with two open-source models (OpenCV YuNet to find, SFace to
fingerprint). Nothing about a face is sent to a third party; the frames that are sent elsewhere have faces
of anyone not confirmed adult blacked out first (see [GOOGLE.md](GOOGLE.md)).

## From faces to people (`release_me/face_grouping.py`)

Each detected face is a *sighting*: the frame, a fingerprint, and whether it is **clear** (at least 4% of the
frame wide, detector score at least 0.9).

1. Clear sightings are grouped by average-link merging (cosine 0.42 or more; averages of groups look more
   alike than single faces do, so this is stricter than the model's 0.363). **Two faces in one frame are never the same person**,
   so groups that were ever seen together are never merged.
2. A group with at least 3 clear sightings is a person. Weaker sightings join a person only if they match at
   the published SFace threshold (cosine 0.363), are not in a frame where that person already appears, and
   the person already has at least 5 clear sightings.
3. What is left is grouped among itself and reported as **brief appearances**, so nobody on screen is
   dropped, but each is labelled "brief appearance: check this is one person".

Every person in a report carries `face_sightings` ("330 (306 clear)") and `identity_reliability`
("solid" or "brief appearance").

## Evidence

One 44-minute episode (720p, about 0.7 Mbps), judged by someone who knows the show:

| | People reported |
|---|---|
| Before: one pass against the nearest running average | 18 (seven real people split up) |
| After | 7 reliable (330, 290, 237, 9, 9, 8, 3 faces) + 9 brief appearances |

The seven groups were confirmed to be one person each. The earlier version attached a blurred face in
sunglasses to a group of three clear faces; the attach rule in step 2 was added for that, and the face now
stays a brief appearance. The decisions were made by looking at crops, so the numbers are from one programme
and are **not yet a validated accuracy figure**.

SFace and YuNet published figures (opencv_zoo READMEs): YuNet 0.834 / 0.824 / 0.708 AP (easy / medium / hard,
WIDER Face); SFace 0.9940 accuracy (the README does not name the data set). Both are for cleaner images than
a compressed broadcast.

## Age (`release_me/age.py`)

The FairFace age model runs on our own servers and gives a probability for each age range. Several clear faces of
each person are averaged, and the result is one of three:

| Result | When | What happens |
|---|---|---|
| Clearly young | Under-20 probability 0.50 or more | Treated as a child (HSE-01), listed under Children |
| Adult | Under-20 at most 0.16, **and** 30-or-over at least 0.50, **and** 3 or more clear faces | No age flag |
| Age check | Everything else | One flag (HSE-04): confirm they are 18 or over |

This is the "Challenge 25" idea: the scan never calls someone in their late teens or twenties an adult. The
model's published accuracy is 0.589 across its age ranges, with 0.42 recall for ages 10 to 19, so it cannot
settle anyone's age; it only decides who a person must check. An age-check face is blacked out before frames go to
Google and in the PDF, like a child's.

## Faces seen for a moment

People with fewer than 3 clear views and 5 seconds or less on screen, and with no name or release match, are gathered
into at most two rows: "Possible children seen briefly" and "Faces seen briefly". Every time and position is kept, so
each can be stepped through and is still on the blur list.

## Four test programmes

| | Single people reported | Gathered |
|---|---|---|
| Escape to the Country | 7 | 9 faces |
| The Rap Game UK | 9 | 2 faces |
| Wife Swap Australia | 9 (3 possible children) | 20 faces, 3 possible children |
| Supernanny | 12 (4 possible children) | 17 faces, 8 possible children |

Only the first was checked by someone who knows the show. The others were judged from pictures of the faces.
The 0.42 rule was added because Wife Swap joined a young boy to an adult woman at 0.363.

## Known limits

* A face the detector never finds (turned away, looking down, very small) is not grouped and not blacked out.
  The report says so. Seen on the test episode in some three-person shots.
* The 4% width and the sighting counts come from four programmes, judged by eye, and the models'
  documentation. They need checking on more programmes, ideally with release headshots.
* Without release headshots nobody is *identified*; people are only grouped.
* **Some known people stay among the brief appearances.** On the test episode, 4 of the 9 brief appearances
  were confirmed (by someone who knows the show) to be people already found: the presenter, the female
  contributor and the male contributor twice. They were 27 to 65 px wide, and matched the right person at
  cosine 0.28 to 0.36, just under the 0.363 line. The other brief appearances scored 0.21 to 0.31, so no
  single threshold separates them without risking wrong merges. Position does not help either: with frames
  about 2 s apart, people have moved too far to link a blurred face to a neighbour. A wrong merge can hide
  an unreleased person, an unplaced face only costs the reviewer a look, so the rule stays strict. Better
  fixes to try: a higher-quality master (these faces were 27 to 65 px on a 0.7 Mbps 720p copy), denser
  sampling around faces so they can be tracked.
* Speed: 53 s to find and group 1,562 frames on four CPU cores; the grouping itself takes under a second.
* Run on a few hundred real faces, brief appearances are the place to look for a split person or a
  merged pair. A reviewer can now **merge** two findings that are one person (see REVIEW.md). Splitting
  one finding that holds two people is not built: it needs the individual faces, not just the boxes.
