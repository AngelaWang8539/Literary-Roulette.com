# Credits, licences and rules to keep

## Project Gutenberg

All book text comes from [Project Gutenberg](https://www.gutenberg.org/), made by volunteers and run by the Project Gutenberg Literary Archive Foundation.
Please [donate](https://www.gutenberg.org/donate/) and read their [terms of use](https://www.gutenberg.org/policy/terms_of_use.html),
[licence](https://www.gutenberg.org/policy/license.html) and [permissions page](https://www.gutenberg.org/policy/permission.html).

- The books are public domain in the United States. Gutenberg says plainly that this is not a statement about other countries.
- "Project Gutenberg" is a registered trademark of the Project Gutenberg Literary Archive Foundation. Folio Wanderer is not affiliated with or endorsed by it and must never suggest otherwise.
- The catalogue of which books exist comes from Project Gutenberg's offline catalogue (`pg_catalog.csv.gz`). Approximate popularity (download counts) comes from [Gutendex](https://gutendex.com/), an open-source API for the catalogue.
- The mirrors we download from are listed by Gutenberg itself (<https://www.gutenberg.org/MIRRORS.ALL>); as of December 2026 the HTTPS ones are the Project Gutenberg Literary Archive Foundation's server in San Diego and the Old Dominion University mirror in Norfolk, Virginia. Thank you to the people who run them.

## Other material

| What | Licence |
|---|---|
| Lora and Poppins fonts (`static/fonts/`) | SIL Open Font Licence 1.1 (the licence texts sit next to the fonts) |
| Flask, Werkzeug, Jinja2, MarkupSafe, ItsDangerous, Click | BSD-3-Clause |
| Gunicorn, charset-normalizer, Blinker | MIT |
| opencc-python-reimplemented (traditional to simplified Chinese) | Apache-2.0 |

The Folio Wanderer name, logo and artwork belong to the project.

## Rules to keep when you change the project

1. **Stay non-commercial.** The trademark terms allow non-commercial use of the name "Project Gutenberg". If this ever earns money (ads, sales, paid features, sponsorships), stop and read Gutenberg's permissions page first, or ask them.
2. **Link home.** Show a book's source only as a link to its page on gutenberg.org (`/ebooks/<number>`), not to individual files. Keep the Support Project Gutenberg link in the footer and on the About page.
3. **Stay United States only in what we claim.** Say "public domain in the United States", never "public domain" alone.
4. **Be a polite client.** Download from the verified mirrors in `source.MIRRORS`, keep the pause between downloads (`FW_SOURCE_MIN_INTERVAL`), keep the contact in the User-Agent (`FW_CONTACT_EMAIL`), and keep the main site a last resort. Do not add a mirror that Gutenberg does not list.
5. **No endorsement.** Keep the "not affiliated" sentence on the About page and in the README.
6. **Names.** The project is Folio Wanderer, settings start with `FW_`, and nothing should bring back the old name. `tests/test_brand.py` fails if it comes back.
