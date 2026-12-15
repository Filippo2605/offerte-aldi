# Offerte Aldi

A small personal web app that shows Aldi Belgium's current and next-week offers in
Italian, sorted by discount, with links to the weekly brochure. It can be added to
an iPhone's home screen and works offline with the last data it loaded.

## How it works

- `aldi_scraper.py` reads Aldi's public French offer and brochure pages (4 pages a
  run, robots.txt respected, 5 s between requests), works out each discount and
  writes `web/data/offers.json`. It also keeps a local price history in
  `data/deals.db` when run without `--no-save`.
- `translate.py` translates into Italian: labels, sizes and dates by rules; product
  names from `data/translations.json`, asking the free MyMemory service only for
  names it has never seen (about 5,000 characters a day). Edit that file to fix
  any translation.
- `web/` is the app: `index.html`, `manifest.webmanifest`, `sw.js` (offline) and
  the icons (`tools/make_icons.py` redraws them).
- `.github/workflows/update.yml` runs the scraper every morning and publishes `web/`
  with GitHub Pages.

Only the Python standard library is used.

## Run it on the laptop

```bash
python3 aldi_scraper.py              # fetch, translate, save, print the top 25
python3 aldi_scraper.py --offline    # re-read the saved pages, no request to Aldi
cd web && python3 -m http.server 8000   # then open http://localhost:8000
```

To try it on the iPhone over home Wi-Fi: `python3 -m http.server 8000 --bind 0.0.0.0`
in `web/`, then open `http://<laptop-ip>:8000` in Safari.

## On the iPhone

Open the app's address in Safari, tap Share → "Add to Home Screen". It then opens
full screen like an app. A banner appears when a new weekly brochure is out.

## Limits

- The brochure pages are images on Aldi's brochure host, which forbids automated
  access; the app links to Aldi's own viewer instead of copying them.
- When Aldi changes its page layout, the scraper finds 0 offers and says so; the
  saved pages in `data/raw/` make it quick to fix.
- Validity dates come from the nearest dated heading above each group of offers;
  the "Specials" groups may show the weekend dates by mistake.
