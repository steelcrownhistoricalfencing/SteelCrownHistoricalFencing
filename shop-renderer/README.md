# Steel Crown Printful rendering (test only)

This service only creates **mockup tasks**, never orders, payments or fulfillment.
It is separate from the static GitHub Pages website. Public clients may submit
one of seven allowlisted sizes and a maximum 18-character name. The API limits
task creation to two per minute globally, deduplicates requests, uses
unguessable job IDs, polls no more often than every 12 seconds, and expires
in-memory tasks after 30 minutes. Free hosting may sleep and discard tasks.

## Deploy on a free Render web service

- Root directory: `shop-renderer`
- Build: `pip install -r requirements.txt`
- Start: `gunicorn --workers 1 --threads 4 --timeout 60 --bind 0.0.0.0:$PORT server:app`
- Health check: `/healthz`
- Environment: `PRINTFUL_TOKEN` (secret account-level private token with
  product templates read access, no order permissions), `PRINTFUL_STORE_ID`
  (the intended Printful API/manual store ID), `PUBLIC_BASE_URL` (the service
  HTTPS URL). Never commit the token. `/api/config` returns only readiness.
- The frontend's `data-preview-api` must be set to the service's verified URL.

## Artwork

The initial request passes saved template 112524645 to the official Printful
Mockup Generator, using catalog variant IDs retrieved from the template and
Printful catalog. A template can reproduce its existing design, **not change
its text**. The API documents `printfiles` in its completed task response;
inspect whether actual source panels are returned for this product. Do not
treat a product mockup as a printable design. 

To enable personalized mockups, acquire the approved name-free source panel
artwork and verify the selected font, actual ink color, and safe name box for
each size. The file compositor uses Printful's CUT-SEW variant printfile
dimensions and refuses to proceed when a placement or dimension differs.
Create `artwork/manifest.json` in the service directory only after verification.
Example structure (numbers and colors must come from the approved design):
```json
{
  "reviewed": false,
  "template_id": 112524645,
  "font": "artwork/approved-font.ttf",
  "name_color": "#ffffff",
  "product_options": {},
  "sizes": {
    "M": {
      "panels": {
        "front": "artwork/m-front.png",
        "back": "artwork/m-back-no-name.png"
      },
      "name_box": [0, 0, 0, 0]
    }
  }
}
```
The example omits other required jacket panels intentionally. Add ALL of the
variant's required placements based on the Printful specification; do not
assume the front/back example is complete. The full production files stay
separate from the smaller PNG copies made solely for mockup generation.
True name previews remain unavailable until those assets are reviewed.
Generated artwork is exposed through short-lived, unguessable URLs solely
so Printful can retrieve it. Do not use the prototype for real checkout.

Official API: https://developers.printful.com/docs/#tag/Mockup-Generator-API
