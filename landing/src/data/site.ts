// Content shared by the landing page sections. Prices and limits mirror backend/app/core/plans.py.

// The Owlvoice app (sign-in for people with an account; the demo opens there too).
export const APP_URL = "https://collectiq-ai-dlxu.onrender.com";
export const GITHUB_URL = "https://github.com/Ahmed-Bakier/collectiq-ai";
export const CONTACT_EMAIL = "info@getowlvoice.com";
export const TRIAL_DAYS = 7;

export const NAV_LINKS = [
  { href: "#product", label: "Product" },
  { href: "#how-it-works", label: "How it works" },
  { href: "#pricing", label: "Pricing" },
  { href: "#faq", label: "FAQ" },
];

export interface PlanCard {
  id: "trial" | "pro" | "agency";
  name: string;
  tagline: string;
  monthly: number | null; // USD per month; null = free
  yearly: number | null; // USD per year
  features: string[];
  highlight?: boolean;
}

export const PLANS: PlanCard[] = [
  {
    id: "trial",
    name: "Free trial",
    tagline: `Everything in Pro for ${TRIAL_DAYS} days. No card needed.`,
    monthly: null,
    yearly: null,
    features: ["Up to 2 team members", "150 open invoices watched", "400 AI actions", "Autopilot, AI Assistant and payment checks"],
  },
  {
    id: "pro",
    name: "Pro",
    tagline: "For freelancers and consultants.",
    monthly: 29,
    yearly: 279,
    features: [
      "Up to 2 team members",
      "150 open invoices watched",
      "400 AI actions a month",
      "Autopilot, AI Assistant and payment checks",
      "Payment links and QR codes",
    ],
    highlight: true,
  },
  {
    id: "agency",
    name: "Agency",
    tagline: "For small agencies and teams.",
    monthly: 79,
    yearly: 759,
    features: [
      "Up to 5 team members",
      "1,000 open invoices watched",
      "2,500 AI actions a month",
      "Autopilot, AI Assistant and payment checks",
      "Payment links and QR codes",
    ],
  },
];

export const FAQ = [
  {
    q: "Is Owlvoice available today?",
    a: "Owlvoice runs today on PayPal Sandbox, PayPal's test environment, and you can try the demo right away: answer four quick questions and it opens, no sign-up. Join the waitlist and we will email you when it works with live PayPal accounts.",
  },
  {
    q: "What do I need to use Owlvoice?",
    a: "A PayPal Business account that sends invoices with PayPal Invoicing. You connect it once; Owlvoice reads your invoices from PayPal, so there is nothing to import.",
  },
  {
    q: "Does Owlvoice message my clients without asking me?",
    a: "No. Owlvoice proposes each reminder or invoice send, with the exact message, and waits for your approval. You can edit it or ask the AI to rewrite it in another tone or language first.",
  },
  {
    q: "How are reminders sent?",
    a: "Through PayPal's own invoice reminder, so your client gets it from PayPal with the invoice and its pay button. Owlvoice checks the invoice in PayPal before and after sending.",
  },
  {
    q: "Does Owlvoice store my invoices?",
    a: "No. Invoices are read live from PayPal. Owlvoice keeps its proposals, your decisions, an activity log, and the last status it saw for each invoice so it can tell you when one is paid.",
  },
  {
    q: "What happens after the free trial?",
    a: "You choose Pro or Agency. If you don't, your workspace is paused, not deleted: you can still see everything, and it starts working again when you subscribe.",
  },
  {
    q: "Can I cancel anytime?",
    a: "Yes. Your plan keeps working until the end of the period you paid for, and you are never charged twice for the same days.",
  },
];
