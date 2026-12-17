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
