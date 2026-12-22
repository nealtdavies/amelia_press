# Release Me — finding and grouping faces

Faces are found and matched on our own servers with two open-source models (OpenCV YuNet to find, SFace to
fingerprint). Nothing about a face is sent to a third party; the frames that are sent elsewhere have faces
of anyone not confirmed adult blacked out first (see [GOOGLE.md](GOOGLE.md)).

## From faces to people (`release_me/face_grouping.py`)

Each detected face is a *sighting*: the frame, a fingerprint, and whether it is **clear** (at least 4% of the
frame wide, detector score at least 0.9).

1. Clear sightings are grouped by average-link merging. **Two faces in one frame are never the same person**,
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

## Known limits

* A face the detector never finds (turned away, looking down, very small) is not grouped and not blacked out.
  The report says so. Seen on the test episode in some three-person shots.
* The 4% width, the 3 and 5 sighting counts and the 0.363 threshold come from one programme and the models'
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
* Age is not estimated yet, so every person is treated as not confirmed adult.
* Speed: 53 s to find and group 1,562 frames on four CPU cores; the grouping itself takes under a second.
* Run on a few hundred real faces, brief appearances are the place to look for a split person or a
  merged pair. A reviewer can now **merge** two findings that are one person (see REVIEW.md). Splitting
  one finding that holds two people is not built: it needs the individual faces, not just the boxes.
