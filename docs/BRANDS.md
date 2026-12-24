# Brands, business names and trade marks

What counts as a brand finding, and what it takes to be flagged. The policy is the product owner's
(2026-12-22, rules HSE-05 to HSE-07); the BBC and Ofcom clauses are in [COMPLIANCE_RULES.md](COMPLIANCE_RULES.md).

| What is on screen | One camera shot | Two or more shots | Rule |
|---|---|---|---|
| **Well-known brand** (Samsung, Nissan, Guinness) | Cover or clear | Cover or clear, and possible undue prominence | HSE-06, BRD-06 |
| **Trade mark image** with no name on it (Mickey Mouse) | Cover or clear | The same, and possible undue prominence | HSE-07, BRD-06 |
| **Ordinary business name** (a shop front, a van, a slogan T-shirt) | Nothing to do, not listed | Possible undue prominence: check | HSE-05, BRD-06 |
| **Badge or logo nothing can name** | Identify it, then cover or clear | The same, still one row per wearer | HSE-08 |
| The channel's or producer's own brand, as listed at upload | Not required | Not required | |

A close-up (BRD-02), a lingering shot (BRD-03) or a spoken mention (BRD-04, BRD-05) of a well-known brand is flagged as well.

## How each is found

* **Well-known brand:** Google's logo service. Google describes it as
  [detecting popular product logos](https://docs.cloud.google.com/vision/docs/detecting-logos), so a logo it can name
  is by definition a well-known one. No list of "big" brands is kept.
* **Business name:** lettering the text stage reads (`signs.py`). Different readings of one sign are joined, and so are
  the lines of one notice. Captions, the programme's title, the channel's own brands and signs already reported as
  logos are left out. So is lettering under 2% of the picture height: names a person agreed with measured 2.5% and
  up, menus on a computer screen and small print on packets 1.8% and down.
* **A brand's own packaging:** wording that shares half its shots with a brand seen three times as often is noted on
  that brand's row instead of having its own.
* **The same logo again:** a second pass on our own server looks for each named logo in the camera shots where it was
  not counted. See [Finding a logo again](#finding-a-logo-again).
* **Trade mark image:** the names in Google's web answer for a picture (`trademarks.py`). A plain three-circle mouse
  silhouette, drawn for a test, came back as "Mickey Mouse" (1.10) and "Disney logo" (0.71).

## Which logo names are believed

Google gives a name and a score, and either can be wrong, so the lettering on each logo is read as well:

| Lettering | Result |
|---|---|
| Contains a telling word of the name | Name kept |
| Plainly says something else ("GEMITE" for Marmite, "B" for LOS40) | Unclear, for a person to name |
| Nothing readable, or only the start of a word ("citi" on the Citibank tower) | Name kept from a score of 0.80, otherwise unclear |
| Only part of the name, score under 0.80 | The part read leads: "Boss (possibly Boss Audio)" was the Hugo Boss shop |
| An unclear logo carrying a brand's name that is already reported | Counted with that brand |

An unclear logo's row gives the time and what is written on it, not the name the service offered. On eight test
programmes most of those names were wrong, including a political party for a Union Jack heart, and the row is
printed in the signed report.

Looking the close-up up online was tried on 53 close-ups from six programmes and is not used: it named the brand on two,
both already known, and otherwise answered "darkness", "Text messaging" or "French fries".

A US national laboratory [tested the same Google service][sandia] on 283 labelled pictures. It found 54% of logos in busy
scenes and 77% of logos on their own, and named 48.5% of general logos correctly. It noticed 95% of the lettering in logos
and read 75% of it. So the lettering is the better witness, a name is never proof, and **some logos will be missed**.

[sandia]: https://www.osti.gov/servlets/purl/2003464

## Unidentified badges and logos

The logo service reports only brands it knows. In The Rap Game UK an ape's-head badge is on screen throughout, and
Google's logo, web and text answers did not name it, on the whole garment or on a tight crop. So `badges.py` asks a
different question, on our own server: is there a logo here at all?

1. **Look close.** Up to 12 close-ups of each main person's clothing, spread through the programme.
2. **Find anything like a logo**, with OWLv2, a model that finds things from a description.
3. **Look again, closer.** "Logo" must beat a necklace, a collar, a zip, a tattoo and nine other things.
4. **Drop what already has a name**, by its place in the picture or the lettering read on it.
5. **One row per wearer**, however many shots it is in.

On the four test programmes, judged by eye:

| Programme | Rows added | What they are | Rows in the report |
|---|---|---|---|
| The Rap Game UK | 2 | Ape's-head sweatshirt; graffiti-style hoodie | 23 |
| Wife Swap Australia | 1 | One man's two printed T-shirts | 30 |
| Supernanny | 1 | One man's printed T-shirt and polo-shirt logo | 22 |
| Escape to the Country | 2 | Two archers' club and kit logos | 22 |

Every row was a real badge or print. One box inside a Rap Game row was the BBC's own microphone. The first look takes
about 1.5 to 2 minutes a programme on four processor cores; the lettering costs about $0.0015 a badge.

### Is this how others do it?

Yes. Published systems for brands not known in advance work in two stages: find anything that looks like a logo, then
work out whose it is.

* [Bastan and others, 2022](https://arxiv.org/abs/1911.07440) (Amazon, Pinterest and others): one detector for "logo
  or not", tuned to miss little, with false finds filtered out in the second stage. It found 96.2% of logos on its
  own test set, and 76.9% on a different set it was not trained on.
* [Tüzkö and others, 2017](https://arxiv.org/abs/1710.10891) (Fraunhofer and Karlsruhe Institute of Technology): the
  same design, detection and then comparison.
* [Logo-VGR, 2025](https://arxiv.org/abs/2509.25811): four large general AI models, choosing the right brand from
  three candidates, were right 67% to 90% of the time (Gemini 2.5 Pro: 67% and 89% on its two test sets). So a brand
  name from such a model should be a suggestion for the reviewer, not an answer.

What those systems have and this one does not is a **library of known logos** to match against. Two ways to add one
are open: ask Gemini for a suggested name once its key exists, and remember each badge a reviewer names so the next
programme recognises it. Neither is built.

## Finding a logo again

The logo service misses logos that are plainly there. Asking it again did not help: on five pictures it had missed,
its newer model ([`builtin/latest`](https://docs.cloud.google.com/vision/docs/reference/rest/v1/Feature)) found the
same nothing, and cutting each picture into four overlapping pieces (the idea of
[sliced inference](https://arxiv.org/abs/2202.06934)) recovered one of them at five times the cost. Its settings offer
no score threshold to lower.

So `logo_search.py` takes each logo the service did find as an example and looks for the same shape itself, with SIFT
features, a ratio test and a homography, as in
[OpenCV's tutorial](https://docs.opencv.org/4.x/d1/de0/tutorial_py_feature_homography.html) (ratio 0.7, at least 10
matches; [Hugging Face's course](https://huggingface.co/learn/computer-vision-course/unit1/feature-extraction/feature-matching)
uses the same ratio test). The same technique has been used to
[measure sponsor logos in sports video](https://pmc.ncbi.nlm.nih.gov/articles/PMC13874193/). Nothing is sent anywhere
and there is no charge per picture.

Measured on 24 December 2026 on the programme that showed the fault (Hotel Chocolat, 46 minutes, 1,053 camera shots,
brand already counted in 63):

* **85 further shots were found, and all 85 were checked by eye as the logo**, including half-hidden and dim ones.
* A second programme, searched with the same examples, gave no match in 599 pictures.
* Two of the service's 35 finds were not the logo but the programme's own QR graphic, which names the brand. Used as
  examples they matched the graphic in 59 more shots. A graphic stays in one spot over unrelated pictures, so an
  example that does that over three of them is no longer used. A camera setup that is used again looks alike and is
  still counted.
* Every extra example found more, so up to 40 are used for a brand (160 shared between all the brands, at least 8
  each). Two pictures a shot found 83 of the 85.

Then the product's own code was run on the saved results of eight programmes, and every shot it added was checked by
eye. **105 shots were added and none was wrong:**

| Programme | Added | Newly flagged (was one shot) |
|---|---|---|
| Hotel Chocolat | 93 (Hotel Chocolat 88, Sharp 4, Mercedes-Benz 1) | Sharp, Mercedes-Benz |
| Wife Swap Australia | 10 (Boston Bruins 9, Harley-Davidson 1) | Harley-Davidson |
| Grand Designs | 2 (Patagonia) | None |
| Supernanny, Escape to the Country, The Rap Game UK, The Apprentice, I Escaped to the Country | 0 | None |

The new finds included lettering on the edge of a monitor, a van's grille badge and shirts partly behind other people.
It adds time: on the four-processor test machine, from nothing to six and a half minutes for a 46-minute programme.

It cannot find a logo the service never found, and it misses ones too small or blurred to have detail. Only named
brands are searched for: not unclear marks, trade mark images, business names read from signs, or the channel's own
brands. The graphic itself still counts where the logo service reported it.

## What a camera shot is

`camera_shots.py`. Frames are sampled at every cut and otherwise every 2 seconds, so a frame that comes sooner marks a
cut. Two sightings in one shot count once.

The cut setting (`RELEASE_ME_SCENE_THRESHOLD`) is **0.15**. At the earlier 0.4, The Rap Game UK had no cuts at all.
FFmpeg's documentation suggests 0.3 to 0.5, but no cut in that programme scored above 0.35. Cuts found at each setting,
in the part of each programme measured:

| Setting | 0.4 | 0.3 | 0.2 | 0.15 | 0.1 |
|---|---|---|---|---|---|
| Escape to the Country | 441 | 471 | 488 | 505 | 544 |
| The Rap Game UK | **0** | 49 | 293 | 348 | 359 |
| Wife Swap Australia | 579 | 601 | 621 | 657 | 756 |
| Supernanny | 290 | 309 | 323 | 345 | 406 |

## Business names on the four test programmes

| Programme | Listed | What it really is |
|---|---|---|
| Wife Swap Australia | Vinnies | Charity shop, inside and out |
| | SKIN JUICE | Product name the logo service does not know |
| | GUOST STORIES | The Ghost Stories game on a shelf |
| The Rap Game UK | SWAGE | Slogan T-shirt |
| Supernanny | House-rules board | False: ordinary wording |
| Escape to the Country | Anthony | Not a business |

Each of these rows now keeps where the wording is on screen (24 December 2026; all 50 such rows on the four
programmes), so the reviewer is shown it. Some are not business names, such as a name plate, a slogan on a
T-shirt or a list of house rules: the picture lets the reviewer dismiss them at a glance.

## Scorecard

Every logo, sign, picture and place row on eight programmes, as the reviewer's card shows it, marked on 24
December 2026. The marking is one reading by eye, not an independent audit. **97 rows, about 19 wrong:**

| Fault | About | Why it is still there |
|---|---|---|
| The programme's own graphics read as signs (map place names, a wishlist card) | 4 | Own graphics are only recognised while the title is on screen |
| A brand already listed, listed again | 4 | The second copy is too small to read |
| Wording that is no business (name plate, house rules, slogan) | 5 | Text reading cannot tell a business name from other words |
| Marks that are no logo (mug flower, window catch, lanyard), or a wrong place | 6 | The service's own judgement |

Run the same marking again after a change, on the same programmes, to see whether it helped.

The same day, a sign's shots began to be counted from every sighting, as a brand's are. A name held on screen
across a cut was counted once before and so left out. On the eight programmes this added one row (a product name on
show in several shots) and removed none.

That row was "The Advent Calendar", on Hotel Chocolat's own boxes, which showed a second fault. The logo service
had returned nothing for some of those pictures although the text reader read the name on them, and the reading was
thrown away as a repeat of a brand already listed. **A brand is now also counted where its whole name is read
exactly and its logo was not picked up** (not from captions, small print or doubtful or very short names). This added
six sightings of Hotel Chocolat, each checked by eye (among them a logo wall, a uniform and an apron), and the
"Advent Calendar" row is now noted on the brand's own row. The other seven programmes did not change. A logo with no
readable name that the service misses is still missed.

## Programmes not used for tuning

Settings were frozen, three new programmes were scanned, and every brand row was checked against its picture.

| Programme | Right | Wrong | Changed as a result |
|---|---|---|---|
| Grand Designs | DeWALT, Patagonia, Technics, Helly Hansen, Dickies, Irwin, Equinor, Fronta (building wrap) | None | |
| The Apprentice | Volkswagen, JP Exotics (a trader's van and stall) | Fish labels listed as a sign; Citi listed as unclear | Lettering size; start of a word counts |
| Hotel Chocolat | Hotel Chocolat and eight others | LOS40 (Ballantine's), Boss Audio (Hugo Boss), 33 unrelated readings in one row | Initials rule; partial names; each reading must match a group's first sign |

A fourth, I Escaped To The Country in Cornwall, was read with those changes already made: ADT (an alarm box) and Yamaha
(a box on a shelf) are right, and none is wrong. Its two repeated names are false: village names on a map graphic and the
"wishlist" caption cards. Telling those from a business needs the language step below. Counties, big cities and
countries are now left out by name.

The Hotel Chocolat fault is known as chaining. Work on grouping people in television programmes stops it with a strict limit on
every merge ([Brown et al. 2021, section 3.1](https://arxiv.org/abs/2105.09939)); the same principle is used here.
Programmes that prompted a change no longer count as unseen.

## Limits

* The text stage reads up to 300 shots spread through a 45-minute programme, not all of them. A name in two shots is
  missed if only one of them was read.
* It cannot tell a business name from other wording. That is a language task; the planned route is the Gemini call
  that already looks for facts, once its key exists.
* **Unnamed badges are looked for on the main people's clothing only**, in up to 96 close-ups per 45 minutes. A badge
  on a bag, a wall or someone glimpsed is missed, and every report says so. The Rap Game UK's yellow hoodie print,
  mostly hidden by a microphone in the shots examined, was missed.
* The two badge scores were set on the four test programmes. On the three new ones, badge rows were a mix of real
  logos and patterns or objects held in front of clothing.
* Trade mark images are looked for in whole shots and in pictures and posters, within those stages' limits. Prints on
  clothing are not looked up: 80 lookups of clothes, bags and cushions in two programmes named no trade mark.
* No test programme contains a known character, so this is proven only on the drawn silhouette. The Guinness toucan
  has not been tested.

## Sources for the owners named in `trademarks.py`

Read as search summaries, not full pages, because the sites are not reachable from the development environment.
**The owner shown is a pointer for the reviewer, not a legal finding.**

* Mickey and Minnie Mouse: [UK Intellectual Property Office](https://ipo.blog.gov.uk/2024/03/07/mickeys-adventure-into-the-public-domain/),
  [Duke Law](https://web.law.duke.edu/cspd/mickey/). The 1928 drawing is out of copyright in the US; the trade marks stand.
* Guinness and its toucan: [Guinness Storehouse](https://www.guinness-storehouse.com/en/whats-hoppening/history-of-guinness-toucan),
  [VinePair](https://vinepair.com/articles/history-guinness-toucan-ads/).
* Pooh, Pokémon, Hello Kitty, Mario, Spider-Man, Batman, Star Wars:
  [list of media franchises](https://en.wikipedia.org/wiki/List_of_highest-grossing_media_franchises).
* Bugs Bunny and Superman: [Anagram's proprietary rights notice](https://www.anagramballoons.com/anagram/media/documents/pdfs/ProprietaryRights.pdf).
* Peppa Pig and SpongeBob: [Licensing International](https://licensinginternational.org/best-brand-animated-2025).
* Michelin Man, Tony the Tiger, Ronald McDonald, Colonel Sanders, Green Giant, Energizer Bunny:
  [Fabrik](https://fabrikbrands.com/branding-matters/logofile/brand-mascots-famous-mascot-logos/),
  [Dream Farm](https://dreamfarmagency.com/blog/popular-brand-mascots/).
