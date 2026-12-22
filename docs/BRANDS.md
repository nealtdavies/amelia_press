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
  logos are left out.
* **Trade mark image:** the names in Google's web answer for a picture (`trademarks.py`). A plain three-circle mouse
  silhouette, drawn for a test, came back as "Mickey Mouse" (1.10) and "Disney logo" (0.71).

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
| | DOG TRA | False: a misreading of the 1Xtra sign |
| Supernanny | House-rules board | False: ordinary wording |
| Escape to the Country | Anthony | Not a business |

## Limits

* The text stage reads up to 300 shots spread through a 45-minute programme, not all of them. A name in two shots is
  missed if only one of them was read.
* It cannot tell a business name from other wording. That is a language task; the planned route is the Gemini call
  that already looks for facts, once its key exists.
* **Unnamed badges are looked for on the main people's clothing only**, in up to 96 close-ups per 45 minutes. A badge
  on a bag, a wall or someone glimpsed is missed, and every report says so. The Rap Game UK's yellow hoodie print,
  mostly hidden by a microphone in the shots examined, was missed.
* The two scores were set on the four test programmes. Programmes not used for tuning will show how well they hold.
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
