# Release Me — finding and grouping faces

Faces are found and matched on our own servers with two open-source models (OpenCV YuNet to find, SFace to
fingerprint). Nothing about a face is sent to a third party; the frames that are sent elsewhere have faces
of anyone not confirmed adult blacked out first (see [GOOGLE.md](GOOGLE.md)).

## Finding faces (`release_me/providers/local_faces.py`)

| Choice | Why |
|---|---|
| Each frame is searched at full size and again at 640 px wide | YuNet is made for faces of about 10 to 300 px ([README][yunet]), so it misses HD close-ups at full size |
| A score of 0.8 counts as a face | The demo default of 0.9 misses plain faces: [one project][fuzzy] saw selfie faces at 0.86 and 0.88, and [another][bjk] found no face in a selfie. On our four programmes every 0.8+ sample checked by eye was a real face |
| A score of 0.5 to 0.8 is not reported, but is blacked out before a frame goes to Google | Many are not faces (sheep, apples, microphones), but some are children turned away |

At 0.8 with both sizes the four programmes give 7,919 faces, against 4,882 at 0.9.

## From faces to people (`release_me/face_grouping.py`)

Each face is a *sighting*: its frame, a fingerprint, a clarity score, and the *run* it is part of. It is
**clear** if its eDifFIQA clarity score is 0.35 or more ([model][ediffiqa]; its README puts good portraits above
0.5). Size is not used: it says little about blur, profile or lighting.

| Step | Rule | Where it comes from |
|---|---|---|
| Runs | A face that stays put from one frame to the next in one shot is one person | Every video study read, e.g. [MuHPC][muhpc], [VideoClusterNet][vcn] |
| Never the same | Two faces in one frame are two people | The same studies |
| Merge limit **per programme** | Just above the likeness of the two most similar people seen together in that programme, kept between 0.50 and 0.60 | MuHPC section 3.4 sets its voice limit this way |
| People | A group with at least 3 clear sightings | Clear faces decide who exists; unclear ones only join ([VideoClusterNet][vcn]) |
| Unclear faces | Join a person by their run, or by matching one of that person's looks at 0.42 or more, if the person was seen in at least 4 separate moments | Guards against a few near-identical frames attracting strangers |
| Averages | Weighted by clarity | [C-FAN][cfan] |
| Left over | Unclear faces are followed within their shot only, never matched on likeness | Blurred faces look like each other |

When in doubt people are kept apart ([MuHPC][muhpc] and [Erdos-Renyi clustering][er] both give the reason: one
wrong join spoils a whole group). A child listed twice costs a click; two children listed as one hides a child.

## How it was measured

No one has labelled these programmes, so two facts that need no labels were used: two faces in one frame are
different people (**mixed** counts how often they would be put together if the rule against it were switched off),
and a face staying put in a shot is one person (**split** counts how often it is broken up).

| | Merge limit found | Mixed inside listed people | Split |
|---|---|---|---|
| Escape to the Country | 0.50 (default) | 0.1% | 1.8% |
| The Rap Game UK | 0.56 | 0.5% | 2.0% |
| Wife Swap Australia | 0.60 | 0.2% | 1.1% |
| Supernanny | 0.60 (at the ceiling) | 7.1% | 0.0% |

With the previous rules the mixed figure over all faces was 0%, 59%, 28% and 15%. The two are not the same measure
(the new one covers listed people only, over many more and harder faces), but every listed person was also looked at.
Changing the lowest merge limit from 0.42 to 0.55, or the moments from 3 to 4, moved these figures by under half a
point, so they do not hang on the exact numbers. **They are still not a validated accuracy figure**: that needs
programmes the numbers were not chosen on.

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
| Age check, looks young | Everything else, under-20 at least 0.10 or fewer than 3 clear faces | One warning (HSE-04): confirm they are 18 or over |
| Age check, looks twenty-something | Everything else, under-20 below 0.10 | One note (HSE-04): check that the release gives an adult age |

This is the "Challenge 25" idea: the scan never calls someone in their late teens or twenties an adult. The
model's published accuracy is 0.589 across its age ranges, with 0.42 recall for ages 10 to 19, so it cannot
settle anyone's age; it only decides who a person must check. An age-check face is blacked out before frames go to
Google and in the PDF, like a child's, whether it is a warning or a note.

**Why the adult rule is not simply loosened.** Two programmes not used for tuning, The Apprentice and Hotel Chocolat,
had 11 of 26 and 13 of 35 people down for an age check, nearly all plainly adults. Accepting an
under-20 chance of 0.10 as adult would have cleared most of them and none of the teenagers we have. We tested that on the
[FairFace](https://huggingface.co/datasets/HuggingFaceM4/FairFace) test pictures (CC-BY-4.0), one picture per person:

| True age | Pictures | Called adult now | Called adult at 0.10 |
|---|---|---|---|
| 10 to 19 | 700 | 5% | 14% |
| 20 to 29 | 350 | 21% | 68% |
| 30 to 39 | 250 | 63% | 91% |

Calling a teenager an adult is the mistake that matters, so the rule stays and only the prominence of the flag changed.
A second model (`dima806/facial_age_image_detection`) was tried as another opinion and separated the people in the
four original programmes less well, so it is not used.

## Faces seen for a moment, or never clearly

These are gathered into at most two rows: "Possible children" and everyone else. They are people with no name or
release match who were never seen clearly, or who had fewer than 3 clear views and 5 seconds or less on screen. Most
are contributors turning away, or photographs on a wall. Every time and position is kept, so each can be stepped
through and is still on the blur list. The software cannot say who they are: on the test programmes an unclear
face was up to 0.5 like people it was known not to be.

| | People listed one by one | Share of all faces found that belong to them | Glimpses gathered |
|---|---|---|---|
| Escape to the Country | 10 | 85% | 174, and 2 of young-looking faces |
| The Rap Game UK | 9 | 93% | 151, and 3 of young-looking faces |
| Wife Swap Australia | 11 (3 possible children) | 77% | 312, and 69 of young-looking faces |
| Supernanny | 10 (4 possible children) | 69% | 443, and 170 of young-looking faces |

## Programmes not used for tuning

The grouping settings were frozen and five new programmes scanned. Each row was judged by eye from up to 12 of its
faces. There were no release headshots, so this is a check by looking, not a measured error rate.

| | Listed | Share of faces | What was wrong |
|---|---|---|---|
| Grand Designs | 22 | 79% | Presenter has two extra short rows (side on, and blurred), a contributor probably one; two stray faces in a teenager's row |
| The Apprentice | 26 | 76% | Nothing seen: all 21 regulars have one row each |
| Hotel Chocolat | 35 | 60% | A few stray faces |
| I Escaped To The Country | 15 | 85% | A dog was listed as a person (fixed below); one stray face |
| The Apprentice, another series | 40 | 86% | A lucky-cat ornament listed as a person (fixed below), a man in a hard hat probably listed twice, and four faces from the channel's trail after the credits. The 19 regulars have one row each |

## Animals (`release_me/animals.py`)

The face detector can accept a dog. For anyone unnamed whose age could not be placed, the picture model used for badges
is asked what is at the place of the face. The person is left out only if every one of up to four pictures is at least
twice as much like an animal as a person and one scores 0.30 or more, and the report then gives the time. Anyone
listed as a child is never asked about, and the face stays blacked out in everything sent to Google.

It was tried on 50 people in seven programmes, three of them with children. It removed the dog (person 0.03 to 0.09,
animal 0.65 to 0.69) and nobody else; an animal was not the best match in any picture of the other 49. "A mask" was, for
three real people, so masks, statues and dolls are not among the questions. Asking about the whole close-up instead of
the exact place called a woman holding a cat "a cat", so that is not done.

An eighth programme, another series of The Apprentice, listed a gold lucky-cat ornament as a person (animal 0.18, 0.28
and 0.54; 2.8 to 9.8 times as much like an animal). The rule had asked for 0.30 and three times in every picture. It now
asks for 0.30 in one and twice in all. Among the 50 people, the nearest real person was 0.63 times in their least
animal-like picture, so the margin is wide. The nine other people asked about in that programme stay too.

## Known limits

* **Young brothers and sisters.** Two sisters in Supernanny are 0.77 alike, more than many pairs of pictures of one
  person. No limit separates them, and they are partly mixed. When a programme has a pair like this the report says
  so and asks for each child listed to be checked.
* A face the detector gives no sign of (turned right away, very small) is not reported and not blacked out. The
  report says so.
* The measured numbers come from four programmes. Five more were checked by eye only; release headshots would allow
  a proper measurement. Without headshots nobody is *identified*; people are only grouped.
* Following a face works only while it stays put: frames are about 2 seconds apart, so a face that crosses the
  picture starts a new run.
* Speed: about 2.5 minutes of one CPU core to find and fingerprint the faces in 1,100 to 1,640 frames, plus the age
  estimates.
* A reviewer can **merge** two findings that are one person (see REVIEW.md). Splitting one finding that holds two
  people is not built.

[yunet]: https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet
[ediffiqa]: https://github.com/opencv/opencv_zoo/tree/main/models/face_image_quality_assessment_ediffiqa
[fuzzy]: https://github.com/dixneuf19/fuzzy-octo-disco/pull/104
[bjk]: https://github.com/badjockeys/bjk-modules/pull/45
[muhpc]: https://arxiv.org/abs/2105.09939
[vcn]: https://arxiv.org/abs/2407.12214
[cfan]: https://arxiv.org/abs/1902.07327
[er]: https://arxiv.org/abs/1709.02458
