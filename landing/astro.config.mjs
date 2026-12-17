// Owlvoice public website (getowlvoice.com): a static Astro site, separate from the app.
import sitemap from "@astrojs/sitemap";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "astro/config";

export default defineConfig({
  site: "https://getowlvoice.com",
  integrations: [sitemap()],
  vite: {
    plugins: [tailwindcss()],
  },
});
