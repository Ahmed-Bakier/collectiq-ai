# Owlvoice landing site

The public website at **getowlvoice.com**: an [Astro](https://astro.build) static site with Tailwind CSS v4, separate from the app in `frontend/`.

```bash
cd landing
npm install
npm run dev      # http://localhost:4321
npm run build    # static files in dist/
```

- Content shared by the sections (links, plans, FAQ) is in `src/data/site.ts`. Prices and limits mirror `backend/app/core/plans.py`: change both together.
- Brand tokens in `src/styles/global.css` match `frontend/src/index.css`.
- `public/images/dashboard.webp` is a screenshot of the app with demo data from PayPal Sandbox; `public/og.png` is the social preview image (1200 x 630).
- No invented numbers, customers or testimonials on this site.

## Waitlist

The forms (hero, final call to action, footer) post to `POST /api/waitlist` on the Owlvoice API.
`PUBLIC_API_URL` (build time, see `.env.example`) chooses the API; by default the live app.

To test locally:

1. `backend/.env`: `LANDING_ORIGIN=http://localhost:4321`, then restart the backend on port 8000.
2. `landing/.env`: `PUBLIC_API_URL=http://localhost:8000`, then `npm run dev`.
3. Sign up on http://localhost:4321 and list the signups with `python scripts/export_waitlist.py` in `backend/`.

## Request a demo

`src/components/RequestDemo.astro` is a dialog with five questions (name, email, business type, invoices a month, PayPal Invoicing). It posts to `POST /api/demo-requests` and opens the app link it gets back. It opens from any element with `data-request-demo="<source>"` (hero, nav, pricing, cta, footer) and from the `#request-demo` address, which the app links to when a demo link has expired. Locally it needs `DEMO_TOKEN_SECRET` in `backend/.env` (see the main README, "Instant demo"), plus the two steps above.
