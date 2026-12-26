# Sign-in, projects, forms and scan settings

## Signing in

People sign in with Google or Microsoft (OpenID Connect). Release Me never sees or stores a password.

| Rule | Why | Source |
|---|---|---|
| A person is known by the provider's permanent id: `sub` for Google, `tid` + `oid` for Microsoft. Never by email | Emails change and can be reassigned | [Google](https://developers.google.com/identity/openid-connect/openid-connect), [Microsoft](https://github.com/MicrosoftDocs/entra-docs/blob/main/docs/identity-platform/id-token-claims-reference.md) |
| Signature, issuer, audience, expiry and nonce are checked, with PKCE (S256) | A token made for someone else, or replayed, is refused | [Authlib](https://docs.authlib.org/), [Microsoft](https://github.com/MicrosoftDocs/entra-docs/blob/main/docs/identity-platform/claims-validation.md) |
| A Microsoft token's issuer must name the same tenant as its `tid` | The shared address serves every tenant | Microsoft, as above |
| A post from another site is refused; the cookie is `HttpOnly`, `SameSite=Lax`, and `Secure` on https | Another site cannot press our buttons | [Starlette](https://www.starlette.io/middleware/#sessionmiddleware) |

A new person names their company, or joins one with an invitation link (single use, 7 days; only its hash is stored).
Everyone in a company sees all its projects. The owner invites and removes people, and deletes episodes and projects.
Anything belonging to another company answers "not found".

### Setting it up

1. Set `RELEASE_ME_BASE_URL` to the public https address and `RELEASE_ME_SESSION_SECRET` to 32 or more random characters.
2. Register the site with Google, Microsoft or both as a web application. The return addresses are
   `<base url>/auth/google/callback` and `<base url>/auth/microsoft/callback`.
3. Set `RELEASE_ME_GOOGLE_CLIENT_ID` / `_SECRET` and `RELEASE_ME_MICROSOFT_CLIENT_ID` / `_SECRET`. A provider without
   them is not offered. Keep the secrets in the server's secret store, never in the repository.

`RELEASE_ME_AUTH_MODE=dev` signs everyone in as one local developer. It refuses to start on a public address.

**Not yet done:** neither provider has been tried live, because the site is not registered with them. The tests sign in
against a stand-in that issues real signed tokens.

## The agreement

Naming a company or joining one needs a tick: the Terms of Service and the Data Processing Agreement. Who accepted,
for which company, when, and the exact text are kept. Anyone who has not accepted the text as it now reads is sent to
`/agreement` before they can open anything, and the programming interface answers 403. With sign-in off
(`RELEASE_ME_AUTH_MODE=dev`) there is nobody to bind, so nothing is asked.

## Projects and episodes

A project is a series. Each episode holds one master, its forms and its report. Forms filed on the project count for
every episode. An episode that has a report cannot be overwritten; the owner can delete it. Deleting an episode removes
its video, report, sign-offs and forms.

## Release forms

* **PDF or photo (JPG, PNG), one form per file.** The name, role, age and guardian are suggested from the form's own
  labels. **Nothing counts until a person has compared it with the form and confirmed it**, and only that person can say
  it is signed: the software does not judge signatures.
* **Spreadsheet (CSV) or JSON.** Used as it stands; see the README for the columns.
* A PDF that contains text is read here. Scans and photos are sent to Google Cloud Vision, only with the `google`
  provider set. A date of birth is turned into an age and not kept; an address is not taken. The original file is kept
  until someone deletes it.
* Forms are matched when the scan starts. Forms added later are **not** matched to a finished report by the software, but
  the reviewer can choose them by name at any time (see [REVIEW.md](REVIEW.md#who-is-this)).

### Names with no photo

Many signed releases have no photo. **Type in names** on a project (every episode) or an episode takes one person a line,
with a role and an age if wanted: `Sam Green, farmer, 42`. Each line is the production's own statement that it holds a
signed release. The scan can match a typed name only to a caption or to a name said aloud; otherwise the reviewer picks
who each person is from the list. A form for the same person replaces the typed name.

## What to list

Every scan looks for everything. The project's setting only decides what is shown, so it can be changed later at no cost.

| | Everything | Standard (default) | Prominent only |
|---|---|---|---|
| Logos and business names | All, even a shop sign in one shot | Big brands, unnamed badges, names in two or more shots | Close-ups and long shots |
| People | Everyone | All but adults passing by | Main people |
| Places | Every suggestion | 45% or more, or named in the programme | Named in the programme |

* Possible children, high-severity flags, artwork, music and facts are always listed.
* So is anything the reviewer has already decided on.
* The report says how many items were left out.
* If a change alters the list in a signed category, that signature is shown as out of date and must be given again.
* A "main person" has a release, or is on screen for 30 seconds or 1% of the programme, whichever is less. That is a
  product default chosen from five test programmes, not a published standard.

## The free test

One scan of up to 10 minutes (`RELEASE_ME_FREE_TEST_MINUTES`; 0 switches it off) for each company. It is also once per
person and once per employer sign-in domain, so making a second company does not earn another. If the scan fails, it is
given back.
